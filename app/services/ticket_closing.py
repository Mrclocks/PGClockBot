"""Closing a ticket with a reason the customer is told: a duplicate of another ticket, or a refusal.

Both send one last staff answer and then close, the same way «✍️ بستن با پیام» does, so the
customer reads the reason in their chat and in their ticket thread.
"""

from __future__ import annotations

from aiogram import Bot
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Ticket
from app.services.numbers import normalize_digits, to_fa_digits
from app.services.ticket_answer_message import StaffAnswer
from app.services.ticket_answers import close_answered
from app.services.ticket_scope import ticket_shop_clause

DUPLICATE_TEXT = "🔁 این درخواست در تیکت #{target} پیگیری می‌شود؛ پاسخ‌ها همان‌جا می‌آید و این تیکت بسته شد."
REJECT_TEXT = "🚫 این تیکت بسته شد.\nدلیل: {reason}"
DEFAULT_REJECT_REASON = "درخواست شما قابل پیگیری نیست."
# A single «.» asks for the default reason.
DEFAULT_MARK = "."
TICKET_NUMBER_DIGITS = 12
NOT_A_DUPLICATE = "این شماره پیدا نشد؛ شمارهٔ تیکت دیگری از همین مشتری را بفرستید."


def parse_ticket_number(text: str | None) -> int:
    raw = normalize_digits(text).lstrip("#")
    if not raw.isdecimal() or len(raw) > TICKET_NUMBER_DIGITS:
        raise ValueError(NOT_A_DUPLICATE)
    return int(raw)


async def duplicate_target(session: AsyncSession, ticket: Ticket, text: str | None) -> Ticket:
    """The ticket ``ticket`` repeats: another ticket of the same customer on the same desk.

    Only the customer's own ticket may be named, since the customer is told its number.
    """
    number = parse_ticket_number(text)
    target = await session.scalar(
        select(Ticket).where(
            Ticket.id == number, Ticket.id != int(ticket.id), Ticket.user_id == int(ticket.user_id),
            ticket_shop_clause(ticket.reseller_id),
        )
    )
    if target is None:
        raise ValueError(NOT_A_DUPLICATE)
    return target


async def close_as_duplicate(
    bot: Bot, session: AsyncSession, ticket: Ticket, text: str | None, *, sender_tg: int, actor_name: str | None
) -> int:
    """Tell the customer where the request continues, then close; returns the other ticket's number."""
    target = await duplicate_target(session, ticket, text)
    message = DUPLICATE_TEXT.format(target=to_fa_digits(int(target.id)))
    await close_answered(bot, session, ticket, StaffAnswer(message), sender_tg=sender_tg, actor_name=actor_name)
    return int(target.id)


def reject_message(text: str | None) -> str:
    reason = (text or "").strip()
    return REJECT_TEXT.format(reason=DEFAULT_REJECT_REASON if reason in ("", DEFAULT_MARK) else reason)


async def close_rejected(
    bot: Bot, session: AsyncSession, ticket: Ticket, text: str | None, *, sender_tg: int, actor_name: str | None
) -> None:
    """Tell the customer why the ticket is refused, then close."""
    answer = StaffAnswer(reject_message(text))
    await close_answered(bot, session, ticket, answer, sender_tg=sender_tg, actor_name=actor_name)
