"""A staff answer from the ticket's conversation screen: saved first, then delivered.

The answer is committed before Telegram is called, so a customer who blocked the bot never loses
an answer staff wrote: it stays in the ticket and in the customer's thread. Delivering also
replaces the customer's previous notice of the ticket and clears the ticket's staff notices; the
answer's message in the customer's chat is recorded so a fresh answer can be taken back.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Ticket, TicketMessage, TicketStatus
from app.services.customer_support import ATTACHMENT_ONLY_TEXT, DOCUMENT, PHOTO
from app.services.notifications import notify_ticket_message
from app.services.ticket_answer_message import StaffAnswer, sent_attachment
from app.services.tickets import TicketAttachment, add_internal_note, add_reply, close_ticket, record_delivery

logger = logging.getLogger(__name__)

NOTE_MARK = "!"
# An answer can be taken back this long after it was sent.
UNDO_WINDOW = timedelta(minutes=5)
UNDO_EXPIRED = "دیگر نمی‌شود این پاسخ را پس گرفت."
ANSWER_MAX = 3500
STAFF_FILE_KINDS = frozenset({PHOTO, DOCUMENT})


def clean_answer(text: str | None, attachment: TicketAttachment | None = None, *, has_file: bool = False) -> str:
    body = (text or "").replace("\r\n", "\n").strip()
    if attachment is not None and attachment.kind not in STAFF_FILE_KINDS:
        raise ValueError("این نوع فایل فرستاده نمی‌شود؛ عکس یا فایل PDF/متنی/تصویری بفرستید")
    if not body:
        if attachment is None and not has_file:
            raise ValueError("پاسخ خالی است")
        return ATTACHMENT_ONLY_TEXT
    if len(body) > ANSWER_MAX:
        raise ValueError("پاسخ خیلی طولانی است")
    return body


def is_note(text: str | None) -> bool:
    """A message that starts with «!» is a staff note, never sent to the customer."""
    return (text or "").lstrip().startswith(NOTE_MARK)


async def answer_ticket(
    bot: Bot, session: AsyncSession, ticket: Ticket, answer: StaffAnswer, *, sender_tg: int, actor_name: str | None
) -> TicketMessage:
    """Save a staff answer and tell the customer; raises ``ValueError`` for an empty, long or closed answer.

    An uploaded file is kept on the ticket once it was sent, as the file id Telegram gave it; when it
    could not be sent, the answer's text stays and ``customer_message_id`` is left empty.
    """
    body = clean_answer(answer.body, answer.attachment, has_file=answer.upload is not None)
    saved = await add_reply(session, ticket, body, int(sender_tg), is_staff=True, attachment=answer.attachment,
                            body_html=answer.body_html if answer.body.strip() else None)
    delivered = StaffAnswer(body, saved.body_html, answer.attachment, answer.upload)
    sent = await notify_ticket_message(
        bot, session, ticket_id=int(ticket.id), subject=ticket.subject, body=body, from_staff=True,
        ticket_user_id=int(ticket.user_id), actor_name=actor_name, ticket_reseller_id=ticket.reseller_id,
        answer=delivered,
    )
    if sent is not None:
        uploaded = sent_attachment(sent, answer.upload) if answer.upload is not None else None
        await record_delivery(session, int(saved.id), int(sent.message_id), attachment=uploaded)
    return saved


async def note_ticket(session: AsyncSession, ticket: Ticket, text: str | None, *, sender_tg: int) -> None:
    """Save the text after «!» as an internal note."""
    await add_internal_note(session, ticket, (text or "").lstrip()[len(NOTE_MARK):], int(sender_tg))


async def close_answered(
    bot: Bot, session: AsyncSession, ticket: Ticket, answer: StaffAnswer, *, sender_tg: int, actor_name: str | None
) -> None:
    """Send a last answer, then close the ticket."""
    await answer_ticket(bot, session, ticket, answer, sender_tg=sender_tg, actor_name=actor_name)
    await close_ticket(session, ticket)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def undoable_answer(messages: Sequence[TicketMessage], sender_tg: int, now: datetime) -> TicketMessage | None:
    """This staff member's answer that may still be taken back: the ticket's latest message, fresh and delivered."""
    visible = [m for m in messages if not m.is_internal]
    if not visible:
        return None
    last = max(visible, key=lambda m: int(m.id))
    is_own = last.is_staff and int(last.sender_id) == int(sender_tg) and last.customer_message_id is not None
    return last if is_own and last.created_at and now - _aware(last.created_at) < UNDO_WINDOW else None


def _ticket_of(message_id: int):
    return select(TicketMessage.ticket_id).where(TicketMessage.id == int(message_id)).scalar_subquery()


@dataclass(frozen=True, slots=True)
class TakenBack:
    ticket_id: int
    customer_message_id: int


async def take_back_answer(session: AsyncSession, message_id: int, *, sender_tg: int, now: datetime) -> TakenBack:
    """Delete the answer when it is still undoable; one atomic delete, so a second tap finds nothing.

    The ticket then waits for whoever wrote the message before it. Raises ``ValueError`` when the
    answer is not this staff member's latest, fresh, delivered answer of an open ticket.
    """
    latest = (
        select(func.max(TicketMessage.id))
        .where(TicketMessage.ticket_id == _ticket_of(message_id), TicketMessage.is_internal.is_(False))
        .scalar_subquery()
    )
    row = (await session.execute(
        delete(TicketMessage)
        .where(
            TicketMessage.id == int(message_id), TicketMessage.id == latest,
            TicketMessage.sender_id == int(sender_tg), TicketMessage.is_staff.is_(True),
            TicketMessage.is_internal.is_(False), TicketMessage.customer_message_id.is_not(None),
            TicketMessage.created_at >= now - UNDO_WINDOW,
            TicketMessage.ticket_id.in_(select(Ticket.id).where(Ticket.status != TicketStatus.CLOSED.value)),
        )
        .returning(TicketMessage.ticket_id, TicketMessage.customer_message_id)
    )).first()
    if row is None:
        await session.rollback()
        raise ValueError(UNDO_EXPIRED)
    ticket_id, customer_message_id = int(row[0]), int(row[1])
    await _restore_status(session, ticket_id)
    await session.commit()
    return TakenBack(ticket_id, customer_message_id)


async def _restore_status(session: AsyncSession, ticket_id: int) -> None:
    previous_is_staff = await session.scalar(
        select(TicketMessage.is_staff)
        .where(TicketMessage.ticket_id == ticket_id, TicketMessage.is_internal.is_(False))
        .order_by(TicketMessage.id.desc()).limit(1)
    )
    status = TicketStatus.ANSWERED.value if previous_is_staff else TicketStatus.OPEN.value
    await session.execute(
        update(Ticket).where(Ticket.id == ticket_id, Ticket.status != TicketStatus.CLOSED.value)
        .values(status=status).execution_options(synchronize_session=False)
    )
