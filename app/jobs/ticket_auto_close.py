"""Close idle answered tickets, then tell each customer once and clear the staff notices."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from sqlalchemy.exc import SQLAlchemyError

from app.db.models import BotUser, Ticket
from app.db.session import SessionLocal
from app.services.platform_identity import deliverable_telegram_id
from app.services.reseller_bots import ShopBotUnavailable, open_notify_bot_for_user
from app.services.ticket_auto_close import ClosedTicket, auto_close_cutoffs, close_idle_tickets, closed_notice
from app.services.ticket_notices import retire_ticket_notices

logger = logging.getLogger(__name__)

# Below Telegram's per-bot limit (about 30 messages a second) with room for the notice cleanup.
SEND_PAUSE_SECONDS = 0.2


async def run_ticket_auto_close(bot: Bot) -> int:
    """Close the due tickets (committed first), then notify; one failing ticket never stops the batch."""
    now = datetime.now(timezone.utc)
    async with SessionLocal() as session:
        try:
            closed = await close_idle_tickets(session, await auto_close_cutoffs(session, now=now))
        except SQLAlchemyError:
            logger.exception("ticket auto-close batch failed")
            return 0
    for item in closed:
        try:
            await _after_close(bot, item)
        except TelegramRetryAfter as exc:
            logger.warning("ticket auto-close notices paused by Telegram for %ss", exc.retry_after)
            await asyncio.sleep(min(float(exc.retry_after), 60.0))
        except (TelegramAPIError, ShopBotUnavailable, SQLAlchemyError, OSError):
            # The ticket is closed already; only the notice is lost.
            logger.warning("ticket auto-close notice failed ticket=%s", item.ticket_id, exc_info=True)
        await asyncio.sleep(SEND_PAUSE_SECONDS)
    return len(closed)


async def _after_close(bot: Bot, item: ClosedTicket) -> None:
    """``bot`` is the main bot, for the platform desk; a shop's customer hears from that shop's bot."""
    async with SessionLocal() as session:
        user = await session.get(BotUser, item.user_id)
        ticket = await session.get(Ticket, item.ticket_id)
        if ticket is not None:
            await retire_ticket_notices(session, ticket)
        chat_id = deliverable_telegram_id(getattr(user, "telegram_id", None))
        if user is None or chat_id is None:
            return
        if item.shop_id is None:
            await bot.send_message(chat_id, closed_notice(item), parse_mode="HTML")
            return
        shop_bot, should_close = await open_notify_bot_for_user(session, user, shop_id=item.shop_id)
        try:
            await shop_bot.send_message(chat_id, closed_notice(item), parse_mode="HTML")
        finally:
            if should_close:
                await shop_bot.session.close()
