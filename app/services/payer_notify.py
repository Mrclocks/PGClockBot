"""Notify the paying end-user (Telegram) about payment/order status changes."""

from __future__ import annotations

import logging

from aiogram.types import InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser
from app.services.notice_links import notice_markup
from app.services.reseller_bots import ATTRIBUTED_SHOP
from app.services.chat_records import keeps_sent

log = logging.getLogger(__name__)


@keeps_sent
async def notify_payer(
    session: AsyncSession,
    user_id: int | None,
    *,
    title: str,
    body: str,
    send_kw: dict | None = None,
    shop_id: int | None | object = ATTRIBUTED_SHOP,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> bool:
    """Send a status message to the payer. Returns True on success.

    ``shop_id`` is the shop the message is about (an order's or payment's shop; None =
    platform); without it the customer's attributed shop's bot is used. ``body`` may be
    a packed rich-text setting value (premium emoji). ``reply_markup`` adds inline buttons under the
    message (for example the support button). Callers
    may also pass prebuilt ``send_kw`` (entities / parse_mode) with a final
    plain ``body`` string.
    """
    if not user_id:
        return False
    user = await session.get(BotUser, int(user_id))
    if not user or not getattr(user, "telegram_id", None):
        return False
    try:
        from app.services.formatting import format_message
        from app.services.reseller_bots import open_notify_bot_for_user
        from app.services.rich_text import outbound_setting_text, unpack_rich_text

        if send_kw is not None:
            text = body
            kw = dict(send_kw)
        else:
            _, ents = unpack_rich_text(body)
            if ents:
                text, kw = outbound_setting_text(body, title=title)
            else:
                text = format_message(title, body)
                kw = {}

        bot, should_close = await open_notify_bot_for_user(session, user, shop_id=shop_id)
        try:
            msg_kw = {"parse_mode": "HTML", **kw}
            if reply_markup is not None:
                msg_kw["reply_markup"] = notice_markup(reply_markup)
            await bot.send_message(user.telegram_id, text, **msg_kw)
        finally:
            if should_close:
                await bot.session.close()
        return True
    except Exception:
        log.warning("notify_payer failed user_id=%s", user_id, exc_info=True)
        return False
