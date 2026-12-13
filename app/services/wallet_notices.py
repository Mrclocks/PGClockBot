"""Telegram notices that money reached a customer's wallet, sent after the credit committed.

One bot per shop, paced under Telegram's per-bot limit; one undeliverable chat never stops the others.
"""

from __future__ import annotations

import asyncio
import logging

from aiogram.types import InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser
from app.services.customer_notice_buttons import customer_notice_markup
from app.services.platform_identity import deliverable_telegram_id
from app.services.reseller_bots import ShopBotUnavailable, open_notify_bot_for_user

logger = logging.getLogger(__name__)

# Below Telegram's per-bot limit (about 30 messages a second).
SEND_INTERVAL_SECONDS = 0.05


async def send_wallet_notices(
    session: AsyncSession, shop_id: int | None, notices: list[tuple[int, str]], *,
    markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Send each ``(user_id, html_text)`` through the shop's bot with ``markup`` (a wallet button by default)."""
    if not notices:
        return
    users = {int(u.id): u for u in (await session.scalars(
        select(BotUser).where(BotUser.id.in_({user_id for user_id, _text in notices})))).all()}
    first = users.get(int(notices[0][0]))
    if first is None:
        return
    wallet_markup = markup or customer_notice_markup(wallet=True)
    try:
        bot, should_close = await open_notify_bot_for_user(session, first, shop_id=shop_id)
    except ShopBotUnavailable:
        logger.info("wallet notice skipped: shop bot unavailable shop=%s", shop_id)
        return
    try:
        for user_id, text in notices:
            chat_id = deliverable_telegram_id(getattr(users.get(int(user_id)), "telegram_id", None))
            if chat_id is None:
                continue
            try:
                await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=wallet_markup)
            except Exception:  # noqa: BLE001 - one undeliverable chat never stops the others; logged
                logger.debug("wallet notice failed user=%s", user_id, exc_info=True)
            await asyncio.sleep(SEND_INTERVAL_SECONDS)
    finally:
        if should_close:
            await bot.session.close()
