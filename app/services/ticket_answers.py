"""A staff answer from the ticket's conversation screen: saved first, then delivered.

The answer is committed before Telegram is called, so a customer who blocked the bot never loses
an answer staff wrote: it stays in the ticket and in the customer's thread. Delivering also
replaces the customer's previous notice of the ticket and clears the ticket's staff notices.
"""

from __future__ import annotations

import logging

from aiogram import Bot
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Ticket
from app.services.notifications import notify_ticket_message
from app.services.tickets import add_internal_note, close_ticket, reply_ticket

logger = logging.getLogger(__name__)

NOTE_MARK = "!"
ANSWER_MAX = 3500


def clean_answer(text: str | None) -> str:
    body = (text or "").replace("\r\n", "\n").strip()
    if not body:
        raise ValueError("پاسخ خالی است")
    if len(body) > ANSWER_MAX:
        raise ValueError("پاسخ خیلی طولانی است")
    return body


def is_note(text: str | None) -> bool:
    """A message that starts with «!» is a staff note, never sent to the customer."""
    return (text or "").lstrip().startswith(NOTE_MARK)


async def answer_ticket(
    bot: Bot, session: AsyncSession, ticket: Ticket, text: str | None, *, sender_tg: int, actor_name: str | None
) -> None:
    """Save a staff answer and tell the customer; raises ``ValueError`` for an empty, long or closed answer."""
    body = clean_answer(text)
    await reply_ticket(session, ticket, body, int(sender_tg), is_staff=True)
    await notify_ticket_message(
        bot, session, ticket_id=int(ticket.id), subject=ticket.subject, body=body, from_staff=True,
        ticket_user_id=int(ticket.user_id), actor_name=actor_name, ticket_reseller_id=ticket.reseller_id,
    )


async def note_ticket(session: AsyncSession, ticket: Ticket, text: str | None, *, sender_tg: int) -> None:
    """Save the text after «!» as an internal note."""
    await add_internal_note(session, ticket, (text or "").lstrip()[len(NOTE_MARK):], int(sender_tg))


async def close_answered(
    bot: Bot, session: AsyncSession, ticket: Ticket, text: str | None, *, sender_tg: int, actor_name: str | None
) -> None:
    """Send a last answer, then close the ticket."""
    await answer_ticket(bot, session, ticket, text, sender_tg=sender_tg, actor_name=actor_name)
    await close_ticket(session, ticket)
