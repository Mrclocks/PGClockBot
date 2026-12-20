"""Notify the paying end-user (Telegram) about payment/order status changes."""

from __future__ import annotations

import logging
import re

from aiogram import Bot
from aiogram.exceptions import TelegramNetworkError, TelegramRetryAfter, TelegramServerError
from aiogram.types import InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.db.models import BotUser
from app.services.chat_records import keeps_sent
from app.services.notice_links import notice_markup
from app.services.reseller_bots import ATTRIBUTED_SHOP, ShopBotUnavailable

log = logging.getLogger(__name__)


async def _enqueue_payer_retry(
    session: AsyncSession,
    user: BotUser,
    *,
    title: str,
    body: str,
    shop_id: int | None | object,
) -> None:
    """Persist a failed payer notice in an isolated session without touching the caller's transaction."""
    # Local imports: customer_action_notices pulls in reminder/bot modules.
    from app.services.customer_action_notices import PAYER_NOTICE_ACTION
    from app.services.customer_notice_queue import add_notice
    from app.services.rich_text import rich_plain_text

    resolved_shop = getattr(user, "reseller_id", None) if shop_id is ATTRIBUTED_SHOP else shop_id
    shop_val = int(resolved_shop) if resolved_shop else None
    plain_body = re.sub(r"<[^>]+>", "", rich_plain_text(body)).strip()
    plain_title = rich_plain_text(title).strip()
    try:
        bind = session.get_bind()
        async_bind = bind if isinstance(bind, AsyncEngine) else AsyncEngine(bind)
        async with AsyncSession(bind=async_bind, expire_on_commit=False) as retry_session:
            add_notice(
                retry_session,
                shop_id=shop_val,
                bot_user_id=int(user.id),
                telegram_id=int(user.telegram_id),
                action=PAYER_NOTICE_ACTION,
                service_name=plain_title or "اعلان پرداخت",
                reason=plain_body,
            )
            await retry_session.commit()
    except Exception:
        log.warning("notify_payer retry enqueue failed user_id=%s", user.id, exc_info=True)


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
    bot: Bot | None = None,
    retry_body: str | None = None,
) -> bool:
    """Send a status message to the payer. Returns True on success.

    ``shop_id`` is the shop the message is about (an order's or payment's shop; None =
    platform); without it the customer's attributed shop's bot is used. ``body`` may be
    a packed rich-text setting value (premium emoji). ``reply_markup`` adds inline buttons under the
    message (for example the support button). Callers
    may also pass prebuilt ``send_kw`` (entities / parse_mode) with a final
    plain ``body`` string, and an already-open ``bot`` matching ``shop_id`` to avoid opening a
    fresh Telegram HTTP session. The retry queue stores its text in plain form, so a ``body`` that
    holds a secret (login details) must come with a secret-free ``retry_body`` to queue instead.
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

        if bot is not None:
            send_bot, should_close = bot, False
        else:
            send_bot, should_close = await open_notify_bot_for_user(session, user, shop_id=shop_id)
        try:
            msg_kw = {"parse_mode": "HTML", **kw}
            if reply_markup is not None:
                msg_kw["reply_markup"] = notice_markup(reply_markup)
            await send_bot.send_message(user.telegram_id, text, **msg_kw)
        finally:
            if should_close:
                await send_bot.session.close()
        return True
    except (TelegramNetworkError, TelegramServerError, TelegramRetryAfter, ShopBotUnavailable, OSError, TimeoutError):
        log.warning("notify_payer transient failure user_id=%s; queuing retry", user_id, exc_info=True)
        queued_body = body if retry_body is None else retry_body
        await _enqueue_payer_retry(session, user, title=title, body=queued_body, shop_id=shop_id)
        return False
    except Exception:
        log.warning("notify_payer failed user_id=%s", user_id, exc_info=True)
        return False
