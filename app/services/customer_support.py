"""Customer support tickets in the bot chat and the Mini App: list, read, open, reply.

Every function takes the ``shop_id`` whose support desk the bot or Mini App is (None is the
platform's): tickets are created with that ``reseller_id``, and only tickets with that same
``reseller_id`` are listed, read or answered, so a shop's customer never reaches another
desk's ticket. Creating and replying go through ``tickets.create_ticket`` and
``tickets.reply_ticket`` so staff see the same tickets and get the same alerts.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from aiogram import Bot
from sqlalchemy import exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Ticket, TicketMessage, TicketStatus
from app.services.formatting import ticket_status_fa
from app.services.notifications import notify_new_ticket, notify_ticket_message
from app.services.numbers import to_fa_digits
from app.services.personal_texts import general_plain_text
from app.services.support_contacts import active_support_contacts, parse_support_contacts, support_chat_url
from app.services.ticket_categories import CategoryError, desk_category_id
from app.services.ticket_notices import retire_ticket_notices
from app.services.ticket_rules import (
    SUBJECT_HINT,
    SUBJECT_MAX,
    SUBJECT_TOO_LONG,
    TICKETS_CLOSED_TEXT,
    TicketRules,
)
from app.services.tickets import TicketAttachment, create_ticket, reply_ticket

logger = logging.getLogger(__name__)

TICKET_LIST_LIMIT = 20
THREAD_MESSAGE_LIMIT = 50
_DEFAULT_SUPPORT_TEXT = "پیام خود را بنویسید؛ تیم پشتیبانی پاسخ می‌دهد."


class SupportError(ValueError):
    """A support rule the customer must see (Persian, safe to show)."""


def _iso(value: datetime | None) -> str | None:
    if not isinstance(value, datetime):
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def support_overview(
    ui: dict, rules: TicketRules, categories: list | None = None, *, reader: BotUser | None = None
) -> dict[str, Any]:
    """Support intro text, the t.me contacts the Mini App can open and the desk's ticket rules."""
    contacts = []
    for contact in active_support_contacts(parse_support_contacts(ui.get("support_contacts"))):
        url = support_chat_url(contact.get("telegram") or "") or ""
        # Only public t.me links open from a WebView; tg:// user ids do not.
        if url.startswith("https://t.me/"):
            contacts.append({"title": str(contact.get("title") or "پشتیبان")[:40], "url": url})
    return {
        "text": general_plain_text(ui, ui.get("support_text"), reader) or _DEFAULT_SUPPORT_TEXT,
        "contacts": contacts,
        "accepts_new": rules.accepts_new,
        "subject_max": SUBJECT_MAX,
        "subject_hint": SUBJECT_HINT,
        "body_max": rules.body_max,
        "categories": [{"id": int(c.id), "title": c.title} for c in categories or []],
    }


def _ticket_row(ticket: Ticket, *, has_new_answer: bool = False) -> dict[str, Any]:
    return {
        "id": int(ticket.id),
        "subject": ticket.subject or "",
        "status": ticket.status,
        "status_fa": ticket_status_fa(ticket.status),
        "is_closed": ticket.status == TicketStatus.CLOSED.value,
        "has_new_answer": has_new_answer,
        "updated_at": _iso(ticket.updated_at or ticket.created_at),
    }


def _customer_ticket_clause(user_id: int, shop_id: int | None):
    desk = Ticket.reseller_id.is_(None) if shop_id is None else Ticket.reseller_id == int(shop_id)
    return (Ticket.user_id == int(user_id)) & desk


def _unread_answer_clause():
    """An answered ticket with a staff answer newer than the last thread the customer opened.

    Message ids only grow, so comparing ids needs no clock; a second staff answer on a ticket that is
    already «answered» is unread again even though the status did not change.
    """
    newer_answer = exists().where(
        TicketMessage.ticket_id == Ticket.id,
        TicketMessage.is_staff.is_(True),
        TicketMessage.is_internal.is_(False),
        TicketMessage.id > func.coalesce(Ticket.customer_seen_message_id, 0),
    )
    return (Ticket.status == TicketStatus.ANSWERED.value) & newer_answer


async def list_customer_tickets(
    session: AsyncSession, user_id: int, *, shop_id: int | None, limit: int = TICKET_LIST_LIMIT
) -> list[dict]:
    """The customer's tickets at this desk, newest first, each saying whether it has an unread answer."""
    rows = await session.execute(
        select(Ticket, _unread_answer_clause().label("has_new_answer"))
        .where(_customer_ticket_clause(user_id, shop_id))
        .order_by(Ticket.id.desc())
        .limit(limit)
    )
    return [_ticket_row(ticket, has_new_answer=bool(unread)) for ticket, unread in rows]


async def count_unread_answers(session: AsyncSession, user_id: int, *, shop_id: int | None) -> int:
    """The customer's tickets at this desk with a staff answer they have not opened yet."""
    count = await session.scalar(
        select(func.count(Ticket.id)).where(_customer_ticket_clause(user_id, shop_id), _unread_answer_clause())
    )
    return int(count or 0)


async def mark_answers_seen(session: AsyncSession, ticket_id: int) -> bool:
    """Record that the customer opened the thread; True when an answer they had not seen became read.

    The guard keeps the marker moving forward only, so two screens opening at once cannot move it back.
    ``updated_at`` is kept as it is: it is when the ticket last changed, and closing relies on it.
    """
    newest_visible = (
        select(func.max(TicketMessage.id))
        .where(TicketMessage.ticket_id == Ticket.id, TicketMessage.is_internal.is_(False))
        .scalar_subquery()
    )
    was_unread = await session.scalar(select(_unread_answer_clause()).where(Ticket.id == int(ticket_id)))
    changed = await session.execute(
        update(Ticket)
        .where(Ticket.id == int(ticket_id), func.coalesce(Ticket.customer_seen_message_id, 0) < newest_visible)
        .values(customer_seen_message_id=newest_visible, updated_at=Ticket.updated_at)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return bool(was_unread) and changed.rowcount == 1


async def _own_ticket(session: AsyncSession, user_id: int, shop_id: int | None, ticket_id: int) -> Ticket:
    ticket = await session.scalar(
        select(Ticket).where(Ticket.id == int(ticket_id), _customer_ticket_clause(user_id, shop_id))
    )
    if ticket is None:
        raise SupportError("تیکت پیدا نشد")
    return ticket


def can_reopen(ticket: Ticket, rules: TicketRules, now: datetime) -> bool:
    """A closed ticket the customer may still answer: it was closed within the reopen window.

    Closing is the last change a ticket gets, so ``updated_at`` is when it was closed.
    """
    if ticket.status != TicketStatus.CLOSED.value or rules.reopen_window is None:
        return False
    closed_at = ticket.updated_at or ticket.created_at
    if closed_at is None:
        return False
    if closed_at.tzinfo is None:
        closed_at = closed_at.replace(tzinfo=timezone.utc)
    return closed_at >= now - rules.reopen_window


async def customer_ticket_thread(
    session: AsyncSession, user_id: int, ticket_id: int, *, shop_id: int | None,
    rules: TicketRules, now: datetime | None = None,
) -> dict[str, Any]:
    """One of the customer's tickets at this desk with its latest messages, oldest first; opening it reads its answers."""
    ticket = await _own_ticket(session, user_id, shop_id, ticket_id)
    latest = list(await session.scalars(
        select(TicketMessage)
        .where(TicketMessage.ticket_id == ticket.id, TicketMessage.is_internal.is_(False))
        .order_by(TicketMessage.id.desc())
        .limit(THREAD_MESSAGE_LIMIT)
    ))
    now = now or datetime.now(timezone.utc)
    thread = {
        **_ticket_row(ticket),
        "can_reply": ticket.status != TicketStatus.CLOSED.value or can_reopen(ticket, rules, now),
        "body_max": rules.body_max,
        "messages": [
            {"id": int(m.id), "from_staff": bool(m.is_staff), "body": m.body or "", "created_at": _iso(m.created_at),
             "attachment": bool(m.attachment_file_id)}
            for m in reversed(latest)
        ],
    }
    # Built before the commit that marks it read; the screen uses ``has_new_answer`` to drop the home badge.
    thread["has_new_answer"] = await mark_answers_seen(session, int(ticket.id))
    return thread


ALREADY_CLOSED_TEXT = "این تیکت قبلاً بسته شده است"
CLOSED_TEXT = "تیکت بسته شد"


async def close_customer_ticket(session: AsyncSession, user_id: int, ticket_id: int, *, shop_id: int | None) -> bool:
    """The customer closes their own ticket at this desk; False when it was already closed.

    One conditional UPDATE claims the change, so a double tap or two screens close it once; the staff
    notices are retired only after the commit, and only by the call that closed it.
    """
    changed = await session.execute(
        update(Ticket)
        .where(
            Ticket.id == int(ticket_id), _customer_ticket_clause(user_id, shop_id),
            Ticket.status != TicketStatus.CLOSED.value,
        )
        .values(status=TicketStatus.CLOSED.value)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    ticket = await _own_ticket(session, user_id, shop_id, ticket_id)
    if changed.rowcount != 1:
        return False
    await retire_ticket_notices(session, ticket)
    return True


SUBJECT_PROMPT = f"موضوع تیکت را بنویسید.\n{SUBJECT_HINT}"


def clean_subject(value: object) -> str:
    """The ticket subject as stored; raises ``SupportError`` when it is empty or too long."""
    if isinstance(value, str) and len(value.strip()) > SUBJECT_MAX:
        raise SupportError(SUBJECT_TOO_LONG)
    return _clean_text(value, field="موضوع", limit=SUBJECT_MAX)


def short_subject(text: str) -> str:
    """``text`` cut to the subject limit with «…», for subjects the bot writes itself."""
    text = " ".join(text.split())
    return text if len(text) <= SUBJECT_MAX else text[: SUBJECT_MAX - 1].rstrip() + "…"


def clean_body(value: object, rules: TicketRules) -> str:
    """A ticket message as stored; raises ``SupportError`` when it is empty or longer than the desk allows."""
    return _clean_text(value, field="متن پیام", limit=rules.body_max)


ATTACHMENT_ONLY_TEXT = "📎 پیوست"
PHOTO = "photo"
DOCUMENT = "document"
# Files staff can open safely; never HTML, SVG or anything a browser would run.
DOCUMENT_TYPES = frozenset({"application/pdf", "text/plain", "image/jpeg", "image/png", "image/webp"})


def check_attachment(attachment: TicketAttachment | None, rules: TicketRules) -> None:
    """Raise ``SupportError`` for a photo or file the desk does not take."""
    if attachment is None:
        return
    if not rules.attachments:
        raise SupportError("ارسال پیوست در پشتیبانی این فروشگاه بسته است؛ متن پیام را بنویسید")
    if attachment.kind not in (PHOTO, DOCUMENT):
        raise SupportError("فقط عکس، PDF یا فایل متنی پذیرفته می‌شود")
    if attachment.size <= 0 or attachment.size > rules.attachment_max_bytes:
        raise SupportError(f"حجم پیوست حداکثر {to_fa_digits(rules.attachment_max_bytes // (1024 * 1024))} مگابایت است")


def body_with_attachment(value: object, attachment: TicketAttachment | None, rules: TicketRules) -> str:
    """The message text; a photo or file may come without a caption."""
    if attachment is not None and not str(value or "").strip():
        return ATTACHMENT_ONLY_TEXT
    return clean_body(value, rules)


def _clean_text(value: object, *, field: str, limit: int) -> str:
    if not isinstance(value, str):
        raise SupportError(f"{field} را بنویسید")
    text = value.replace("\r\n", "\n").strip()
    if not text:
        raise SupportError(f"{field} را بنویسید")
    if len(text) > limit:
        raise SupportError(f"{field} حداکثر {to_fa_digits(limit)} حرف است")
    return text


async def _assert_message_rate(session: AsyncSession, telegram_id: int, rules: TicketRules, now: datetime) -> None:
    sent = await session.scalar(
        select(func.count())
        .select_from(TicketMessage)
        .where(
            TicketMessage.sender_id == int(telegram_id),
            TicketMessage.is_staff.is_(False),
            TicketMessage.created_at >= now - rules.rate_window,
        )
    )
    if int(sent or 0) >= rules.rate_limit:
        raise SupportError("پیام‌های زیادی فرستاده‌اید؛ چند دقیقه بعد دوباره تلاش کنید")


@dataclass(slots=True)
class SupportActor:
    """The customer acting, from the authenticated bot or Mini App user, and the desk they write to."""

    user_id: int
    telegram_id: int
    name: str | None
    shop_id: int | None = None

    @classmethod
    def of(cls, user: BotUser, *, shop_id: int | None) -> SupportActor:
        return cls(int(user.id), int(user.telegram_id), user.full_name or user.username, shop_id)


async def open_customer_ticket(
    session: AsyncSession, actor: SupportActor, *, subject: object, body: object, rules: TicketRules,
    category: object = None, attachment: TicketAttachment | None = None, now: datetime | None = None,
) -> Ticket:
    """Create a ticket at the actor's desk; raises ``SupportError`` before writing anything."""
    if not rules.accepts_new:
        raise SupportError(TICKETS_CLOSED_TEXT)
    subject_text = clean_subject(subject)
    check_attachment(attachment, rules)
    message_text = body_with_attachment(body, attachment, rules)
    await _assert_message_rate(session, actor.telegram_id, rules, now or datetime.now(timezone.utc))
    open_count = await session.scalar(
        select(func.count()).select_from(Ticket).where(
            _customer_ticket_clause(actor.user_id, actor.shop_id), Ticket.status != TicketStatus.CLOSED.value,
        )
    )
    if int(open_count or 0) >= rules.open_limit:
        raise SupportError("چند تیکت باز دارید؛ در همان تیکت‌ها ادامه دهید")
    try:
        category_id = await desk_category_id(session, actor.shop_id, category)
    except CategoryError as exc:
        raise SupportError(str(exc)) from None
    # create_ticket reads None as "the current shop"; the platform desk only runs without one.
    return await create_ticket(
        session, actor.user_id, subject_text, message_text, actor.telegram_id, reseller_id=actor.shop_id,
        category_id=category_id, attachment=attachment,
    )


async def _reopen(session: AsyncSession, ticket: Ticket, rules: TicketRules, now: datetime) -> None:
    """Move a recently closed ticket back to open in one statement, so two replies reopen it once."""
    if rules.reopen_window is None:
        raise SupportError("این تیکت بسته شده است؛ برای ادامه، تیکت تازه بسازید")
    result = await session.execute(
        update(Ticket)
        .where(Ticket.id == int(ticket.id), Ticket.status == TicketStatus.CLOSED.value,
               Ticket.updated_at >= now - rules.reopen_window)
        .values(status=TicketStatus.OPEN.value)
        .execution_options(synchronize_session=False)
    )
    await session.refresh(ticket)
    if result.rowcount != 1 and ticket.status == TicketStatus.CLOSED.value:
        raise SupportError("این تیکت بسته شده است؛ برای ادامه، تیکت تازه بسازید")


async def reply_customer_ticket(
    session: AsyncSession, actor: SupportActor, ticket_id: int, *, body: object, rules: TicketRules,
    attachment: TicketAttachment | None = None, now: datetime | None = None,
) -> Ticket:
    """Add the customer's message to their own ticket at the actor's desk.

    A closed ticket takes the message only within the desk's reopen window, and opens again.
    """
    now = now or datetime.now(timezone.utc)
    check_attachment(attachment, rules)
    message_text = body_with_attachment(body, attachment, rules)
    ticket = await _own_ticket(session, actor.user_id, actor.shop_id, ticket_id)
    if ticket.status == TicketStatus.CLOSED.value and not can_reopen(ticket, rules, now):
        raise SupportError("این تیکت بسته شده است؛ برای ادامه، تیکت تازه بسازید")
    await _assert_message_rate(session, actor.telegram_id, rules, now)
    if ticket.status == TicketStatus.CLOSED.value:
        await _reopen(session, ticket, rules, now)
    return await reply_ticket(session, ticket, message_text, actor.telegram_id, is_staff=False, attachment=attachment)


async def notify_staff(bot: Bot, session: AsyncSession, actor: SupportActor, ticket: Ticket, *, body: str | None) -> None:
    """Alert the desk's staff like the bot does (``bot`` is that desk's bot); a failed alert
    never undoes the saved message."""
    ticket_id, subject = int(ticket.id), ticket.subject
    try:
        if body is None:
            await notify_new_ticket(
                bot, session, ticket_id=ticket_id, subject=subject, user_name=actor.name,
                ticket_user_id=actor.user_id, ticket_reseller_id=actor.shop_id,
            )
        else:
            await notify_ticket_message(
                bot, session, ticket_id=ticket_id, subject=subject, body=body, from_staff=False,
                ticket_user_id=actor.user_id, actor_name=actor.name, ticket_reseller_id=actor.shop_id,
            )
    except Exception:
        # Best-effort alert: the ticket is already committed and listed for staff.
        logger.warning("mini app ticket alert failed ticket=%s", ticket_id, exc_info=True)
