"""The ticket desk in the Mini App: staff read their desk's open tickets, answer and close them.

Who has a desk follows the receipt review in the Mini App: the platform admin answers platform tickets,
a shop owner with the ``tickets`` permission answers that shop's tickets, and a shop's Mini App only
ever serves its own owner. Every read and write is scoped by the shop stamped on the ticket, so a
desk never reaches another shop's tickets. A reply holds the ticket row while it writes, so a second
identical tap returns the saved reply instead of posting it twice; closing is one conditional UPDATE.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from aiogram import Bot
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Role, Ticket, TicketMessage, TicketStatus
from app.services.formatting import customer_name, ticket_status_fa
from app.services.miniapp_auth import resolve_mini_persona
from app.services.notifications import notify_ticket_message
from app.services.numbers import to_fa_digits
from app.services.resellers import get_reseller_profile, has_bot_perm
from app.services.ticket_answer_message import StaffAnswer
from app.services.ticket_canned import fill_canned, list_canned
from app.services.ticket_notices import retire_ticket_notices
from app.services.ticket_scope import ticket_shop_clause
from app.services.ticket_web_answers import light_markup

logger = logging.getLogger(__name__)

DESK_PAGE = 15
THREAD_LIMIT = 50
REPLY_MAX = 3500  # leaves room for the notice card around it in one Telegram message
REPEAT_WINDOW = timedelta(seconds=60)
DESK_TABS = {"waiting": TicketStatus.OPEN.value, "answered": TicketStatus.ANSWERED.value}
NO_DESK = "پاسخ به تیکت‌ها برای حساب شما فعال نیست"
NOT_FOUND = "تیکت پیدا نشد"
CLOSED = "این تیکت بسته شده است"


class DeskError(ValueError):
    """A rule the caller shows to the staff member as it is."""


class DeskDenied(DeskError):
    pass


class DeskNotFound(DeskError):
    pass


@dataclass(frozen=True, slots=True)
class StaffDesk:
    user: BotUser
    shop_id: int | None  # None is the platform desk

    @property
    def sender_tg(self) -> int:
        return int(self.user.telegram_id or 0)


@dataclass(frozen=True, slots=True)
class DeskReply:
    ticket_id: int
    customer_id: int
    shop_id: int | None
    subject: str
    body: str
    repeated: bool  # the same reply was already saved a moment ago; nothing new to send
    body_html: str | None = None


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


async def _shop_owner_may_answer(session: AsyncSession, user_id: int) -> bool:
    profile = await get_reseller_profile(session, int(user_id))
    return profile is not None and bool(profile.is_active) and has_bot_perm(profile, "tickets")


async def staff_desk(session: AsyncSession, user: BotUser, *, shop_scope_id: int | None) -> StaffDesk:
    """The desk this account answers in this Mini App; ``DeskDenied`` when it has none."""
    if shop_scope_id is not None:
        if int(user.id) == int(shop_scope_id) and await _shop_owner_may_answer(session, int(user.id)):
            return StaffDesk(user=user, shop_id=int(shop_scope_id))
        raise DeskDenied(NO_DESK)
    persona = resolve_mini_persona(user)
    if persona == "admin" and (user.role or "") == Role.ADMIN.value:
        return StaffDesk(user=user, shop_id=None)
    if persona == "reseller" and await _shop_owner_may_answer(session, int(user.id)):
        return StaffDesk(user=user, shop_id=int(user.id))
    raise DeskDenied(NO_DESK)


async def has_staff_desk(session: AsyncSession, user: BotUser, *, shop_scope_id: int | None) -> bool:
    try:
        await staff_desk(session, user, shop_scope_id=shop_scope_id)
    except DeskDenied:
        return False
    return True


def _ticket_row(ticket: Ticket, customer: BotUser | None) -> dict[str, Any]:
    return {
        "id": int(ticket.id), "customer_id": int(ticket.user_id),
        "subject": ticket.subject or "",
        "status": ticket.status,
        "status_fa": ticket_status_fa(ticket.status),
        "customer": customer_name(customer, fallback_id=int(ticket.user_id)),
        "updated_at": _iso(ticket.updated_at or ticket.created_at),
    }


async def desk_tickets(
    session: AsyncSession, desk: StaffDesk, *, tab: str, before_id: int | None = None
) -> dict[str, Any]:
    """One page of the desk's tickets in ``tab`` (waiting on staff, or answered), newest first."""
    status = DESK_TABS.get(tab)
    if status is None:
        raise DeskError("فهرست نامعتبر است")
    wanted = (ticket_shop_clause(desk.shop_id), Ticket.status == status)
    query = (
        select(Ticket, BotUser)
        .join(BotUser, BotUser.id == Ticket.user_id, isouter=True)
        .where(*wanted)
        .order_by(Ticket.id.desc())
        .limit(DESK_PAGE + 1)
    )
    if before_id is not None:
        query = query.where(Ticket.id < int(before_id))
    rows = (await session.execute(query)).all()
    page = rows[:DESK_PAGE]
    return {
        "items": [_ticket_row(ticket, customer) for ticket, customer in page],
        "next_before": int(page[-1][0].id) if len(rows) > DESK_PAGE else None,
        # The number over the list is read with its first page only.
        "total": None if before_id else int(await session.scalar(select(func.count(Ticket.id)).where(*wanted)) or 0),
    }


async def _desk_ticket(session: AsyncSession, desk: StaffDesk, ticket_id: int, *, lock: bool = False) -> Ticket:
    query = select(Ticket).where(Ticket.id == int(ticket_id), ticket_shop_clause(desk.shop_id))
    if lock:
        query = query.with_for_update()
    ticket = await session.scalar(query)
    if ticket is None:
        raise DeskNotFound(NOT_FOUND)
    return ticket


async def desk_thread(session: AsyncSession, desk: StaffDesk, ticket_id: int) -> dict[str, Any]:
    """The ticket with its latest messages (internal notes marked) and the desk's canned replies, filled in."""
    ticket = await _desk_ticket(session, desk, ticket_id)
    customer = await session.get(BotUser, int(ticket.user_id))
    latest = list(await session.scalars(
        select(TicketMessage).where(TicketMessage.ticket_id == ticket.id)
        .order_by(TicketMessage.id.desc()).limit(THREAD_LIMIT)
    ))
    canned = await list_canned(session, desk.shop_id)
    return {
        **_ticket_row(ticket, customer),
        "is_closed": ticket.status == TicketStatus.CLOSED.value,
        "reply_max": REPLY_MAX,
        "messages": [
            {"id": int(m.id), "from_staff": bool(m.is_staff), "internal": bool(m.is_internal), "body": m.body or "",
             "created_at": _iso(m.created_at), "attachment": bool(m.attachment_file_id)}
            for m in reversed(latest)
        ],
        "canned": [{"id": int(c.id), "title": c.title, "body": await fill_canned(session, c, ticket)} for c in canned],
    }


def clean_reply(value: object) -> str:
    if not isinstance(value, str):
        raise DeskError("متن پاسخ نامعتبر است")
    text = value.replace("\r\n", "\n").strip()
    if not text:
        raise DeskError("متن پاسخ خالی است")
    if len(text) > REPLY_MAX:
        raise DeskError(f"متن پاسخ حداکثر {to_fa_digits(REPLY_MAX)} نویسه است")
    return text


async def _repeats_last_reply(session: AsyncSession, ticket: Ticket, desk: StaffDesk, body: str, now: datetime) -> bool:
    last = await session.scalar(
        select(TicketMessage).where(TicketMessage.ticket_id == ticket.id)
        .order_by(TicketMessage.id.desc()).limit(1)
    )
    if last is None or not last.is_staff or last.is_internal or int(last.sender_id) != desk.sender_tg:
        return False
    sent_at = last.created_at if last.created_at.tzinfo else last.created_at.replace(tzinfo=timezone.utc)
    return (last.body or "") == body and now - sent_at < REPEAT_WINDOW


async def desk_reply(
    session: AsyncSession, desk: StaffDesk, ticket_id: int, body: object, *, now: datetime | None = None
) -> DeskReply:
    """Save a staff reply and mark the ticket answered; the caller sends the customer's notice after this commits."""
    text, marked = light_markup(clean_reply(body))
    moment = now or datetime.now(timezone.utc)
    ticket = await _desk_ticket(session, desk, ticket_id, lock=True)
    if ticket.status == TicketStatus.CLOSED.value:
        await session.rollback()
        raise DeskError(CLOSED)
    repeated = await _repeats_last_reply(session, ticket, desk, text, moment)
    if not repeated:
        session.add(TicketMessage(ticket_id=ticket.id, sender_id=desk.sender_tg, is_staff=True, body=text,
                                  body_html=marked))
        ticket.status = TicketStatus.ANSWERED.value
    result = DeskReply(int(ticket.id), int(ticket.user_id), desk.shop_id, ticket.subject or "", text, repeated, marked)
    await session.commit()
    return result


async def desk_close(session: AsyncSession, desk: StaffDesk, ticket_id: int) -> bool:
    """Close the ticket; False when it was already closed. Its staff notices are removed after the commit."""
    changed = await session.execute(
        update(Ticket)
        .where(Ticket.id == int(ticket_id), ticket_shop_clause(desk.shop_id), Ticket.status != TicketStatus.CLOSED.value)
        .values(status=TicketStatus.CLOSED.value)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    ticket = await _desk_ticket(session, desk, ticket_id)
    if changed.rowcount != 1:
        return False
    await retire_ticket_notices(session, ticket)
    return True


async def notify_desk_reply(bot: Bot, session: AsyncSession, reply: DeskReply, *, actor_name: str | None) -> None:
    """Send the customer the reply notice the bot sends; the reply is saved whether or not this arrives."""
    try:
        await notify_ticket_message(
            bot, session, ticket_id=reply.ticket_id, subject=reply.subject, body=reply.body, from_staff=True,
            ticket_user_id=reply.customer_id, actor_name=actor_name, ticket_reseller_id=reply.shop_id,
            answer=StaffAnswer(reply.body, reply.body_html),
        )
    except Exception:
        # Best effort: the customer still sees the reply in the bot's and the Mini App's ticket thread.
        logger.warning("mini app desk reply notice failed ticket=%s", reply.ticket_id, exc_info=True)
