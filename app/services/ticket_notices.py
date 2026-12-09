"""Staff notices of a ticket replace each other and go away once the ticket is answered or closed.

Every «🎫 تیکت جدید» / «🎫 پیام جدید تیکت» notice of one ticket shares a replace key, so a staff
chat shows only the latest notice of each ticket that waits for staff. Answering or closing the
ticket, from the bot, the Mini App or the web panel, retires that last notice in every staff chat
of the bot that sent it.
"""

from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import BotChatMessage, Ticket
from app.services.replaceable_notices import clear_notices
from app.services.reseller_bots import open_notify_bot_for_reseller
from app.services.ticket_live_screens import CUSTOMER, refresh_screens, watching

logger = logging.getLogger(__name__)

TICKET_CLOSED_TEXT = "✅ این تیکت بسته شد."
TICKET_ANSWERED_TEXT = "✅ به این تیکت پاسخ داده شد."


TICKET_KEY_PREFIX = "ticket:"


def ticket_notice_key(ticket_id: int) -> str:
    return f"{TICKET_KEY_PREFIX}{int(ticket_id)}"


CUSTOMER_KEY_PREFIX = "ticket-customer:"


def customer_notice_key(ticket_id: int) -> str:
    """The customer's «💬 پاسخ پشتیبانی» notice of one ticket: each answer replaces the one before."""
    return f"{CUSTOMER_KEY_PREFIX}{int(ticket_id)}"


async def withdraw_customer_notice(
    bot: Bot, session: AsyncSession, *, chat_id: int, message_id: int, ticket_id: int
) -> None:
    """An answer was taken back: remove its message from the customer's chat and from the notice records.

    When the answer went into the customer's open ticket screen, that screen is redrawn without it.
    """
    screen = watching(int(bot.id), int(chat_id), int(ticket_id), kind=CUSTOMER)
    if screen is not None and screen.message_id == int(message_id):
        await refresh_screens(bot, session, int(ticket_id), [int(chat_id)], kind=CUSTOMER)
        return
    try:
        await bot.delete_message(chat_id=int(chat_id), message_id=int(message_id))
    except TelegramAPIError:
        logger.warning("taken-back answer could not be removed from the customer's chat", exc_info=True)
    await session.execute(
        delete(BotChatMessage).where(
            BotChatMessage.bot_id == int(bot.id), BotChatMessage.chat_id == int(chat_id),
            BotChatMessage.message_id == int(message_id),
            BotChatMessage.replace_key.startswith(CUSTOMER_KEY_PREFIX, autoescape=True),
        )
    )
    await session.commit()


def _notice_row(bot_id: int, chat_id: int, message_id: int):
    return (
        BotChatMessage.bot_id == int(bot_id),
        BotChatMessage.chat_id == int(chat_id),
        BotChatMessage.message_id == int(message_id),
        BotChatMessage.replace_key.startswith(TICKET_KEY_PREFIX, autoescape=True),
    )


async def ticket_of_notice(session: AsyncSession, *, bot_id: int, chat_id: int, message_id: int) -> int | None:
    """The ticket whose staff notice this message is, or None when it is not one."""
    key = await session.scalar(select(BotChatMessage.replace_key).where(*_notice_row(bot_id, chat_id, message_id)).limit(1))
    raw = (key or "").removeprefix(TICKET_KEY_PREFIX)
    return int(raw) if raw.isdecimal() else None


async def adopt_notice(session: AsyncSession, *, bot_id: int, chat_id: int, message_id: int) -> None:
    """The notice became the ticket's conversation screen: it must not be deleted with the other notices."""
    await session.execute(delete(BotChatMessage).where(*_notice_row(bot_id, chat_id, message_id)))
    await session.commit()


async def _notice_bot(session: AsyncSession, reseller_id: int | None) -> tuple[Bot | None, bool]:
    """The bot that sent this ticket's staff notices, and whether it must be closed afterwards."""
    if reseller_id:
        return await open_notify_bot_for_reseller(session, int(reseller_id))
    # Breaks the import cycle app.bot -> handlers -> services.
    from app.bot import create_bot

    token = (get_settings().bot_token or "").strip()
    return (create_bot(token), True) if token else (None, False)


async def retire_ticket_notices(session: AsyncSession, ticket: Ticket, *, note: str = TICKET_CLOSED_TEXT) -> int:
    """Remove the ticket's last notice from each staff chat; return how many were found.

    Called once the ticket is closed or answered; ``note`` replaces a notice too old to delete.
    Best effort: the ticket is already saved, so a failure only leaves the notice on screen.
    """
    bot, should_close = await _notice_bot(session, ticket.reseller_id)
    if bot is None:
        return 0
    try:
        return await clear_notices(session, bot, ticket_notice_key(ticket.id), resolved_text=note)
    finally:
        if should_close:
            try:
                await bot.session.close()
            except (TelegramAPIError, OSError):
                logger.debug("ticket notice bot close failed ticket=%s", ticket.id, exc_info=True)


async def retire_answered_notices(session: AsyncSession, bot: Bot, ticket_id: int) -> int:
    """Staff answered: the ticket no longer waits for them, so its notice leaves every staff chat of ``bot``."""
    return await clear_notices(session, bot, ticket_notice_key(ticket_id), resolved_text=TICKET_ANSWERED_TEXT)
