"""Tell a customer the decision on their emergency service request, through the request's own desk bot."""

from __future__ import annotations

import html
import logging

from aiogram.exceptions import TelegramAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, ServiceEmergency, UserService
from app.services.numbers import to_fa_digits
from app.services.platform_identity import deliverable_telegram_id
from app.services.reseller_bots import ShopBotUnavailable, open_notify_bot_for_user
from app.services.service_emergency import STATUS_APPLIED, STATUS_REJECTED

logger = logging.getLogger(__name__)

APPLIED_TEXT = "🆘 <b>سرویس اضطراری فعال شد</b>\nسرویس: <code>{name}</code>\n{gb} گیگ و {hours} ساعت به سرویس اضافه شد."
REJECTED_TEXT = "درخواست سرویس اضطراری سرویس <code>{name}</code> تأیید نشد.{note}"


def _name(service: UserService | None, fallback: int) -> str:
    return html.escape(getattr(service, "pg_username", None) or f"#{fallback}")


def decision_text(row: ServiceEmergency, service: UserService | None) -> str:
    name = _name(service, row.service_id)
    if row.status == STATUS_APPLIED:
        return APPLIED_TEXT.format(name=name, gb=to_fa_digits(row.gb), hours=to_fa_digits(row.hours))
    note = f"\n{html.escape(row.note)}" if row.note else ""
    return REJECTED_TEXT.format(name=name, note=note)


async def tell_customer(session: AsyncSession, row: ServiceEmergency) -> None:
    """One notice to the customer about a decision, through the request's own desk bot."""
    user = await session.get(BotUser, int(row.user_id))
    chat_id = deliverable_telegram_id(getattr(user, "telegram_id", None))
    if user is None or chat_id is None or row.status not in (STATUS_APPLIED, STATUS_REJECTED):
        return
    text = decision_text(row, await session.get(UserService, int(row.service_id)))
    try:
        bot, should_close = await open_notify_bot_for_user(session, user, shop_id=row.shop_id)
    except ShopBotUnavailable:
        logger.info("emergency notice skipped: shop bot unavailable shop=%s", row.shop_id)
        return
    try:
        await bot.send_message(chat_id, text, parse_mode="HTML")
    except TelegramAPIError:
        logger.warning("emergency notice failed request=%s", row.id, exc_info=True)
    finally:
        if should_close:
            await bot.session.close()
