"""A staff answer from the ticket's conversation screen: saved first, then delivered.

The answer is committed before Telegram is called, so a customer who blocked the bot never loses
an answer staff wrote: it stays in the ticket and in the customer's thread. Delivering also
replaces the customer's previous notice of the ticket and clears the ticket's staff notices; the
answer's message in the customer's chat is recorded so a fresh answer can be taken back.
"""

from __future__ import annotations

import logging

from aiogram import Bot
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Ticket, TicketMessage
from app.services.customer_support import ATTACHMENT_ONLY_TEXT, DOCUMENT, PHOTO
from app.services.notifications import notify_ticket_message
from app.services.ticket_answer_message import StaffAnswer
from app.services.tickets import TicketAttachment, add_internal_note, add_reply, close_ticket, record_delivery

logger = logging.getLogger(__name__)

NOTE_MARK = "!"
ANSWER_MAX = 3500
STAFF_FILE_KINDS = frozenset({PHOTO, DOCUMENT})


def clean_answer(text: str | None, attachment: TicketAttachment | None = None) -> str:
    body = (text or "").replace("\r\n", "\n").strip()
    if attachment is not None and attachment.kind not in STAFF_FILE_KINDS:
        raise ValueError("این نوع فایل فرستاده نمی‌شود؛ عکس یا فایل PDF/متنی/تصویری بفرستید")
    if not body:
        if attachment is None:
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
    """Save a staff answer and tell the customer; raises ``ValueError`` for an empty, long or closed answer."""
    body = clean_answer(answer.body, answer.attachment)
    saved = await add_reply(session, ticket, body, int(sender_tg), is_staff=True, attachment=answer.attachment,
                            body_html=answer.body_html if answer.body.strip() else None)
    delivered = StaffAnswer(body, saved.body_html, answer.attachment)
    sent = await notify_ticket_message(
        bot, session, ticket_id=int(ticket.id), subject=ticket.subject, body=body, from_staff=True,
        ticket_user_id=int(ticket.user_id), actor_name=actor_name, ticket_reseller_id=ticket.reseller_id,
        answer=delivered,
    )
    if sent is not None:
        await record_delivery(session, int(saved.id), int(sent.message_id))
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
