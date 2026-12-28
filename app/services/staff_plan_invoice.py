"""The invoice of a plan change staff prepared, sent to the customer by the bot of the shop that sold the service."""

from __future__ import annotations

import logging

from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order
from app.services.formatting import format_toman
from app.services.numbers import to_fa_digits
from app.services.staff_notice_card import NoticeCard, NoticeRow, send_notice_card

logger = logging.getLogger(__name__)


async def send_plan_invoice(session: AsyncSession, order: Order, *, customer: BotUser, plan_name: str, reason: str) -> str:
    """Send the order with its payment button; the returned sentence says whether it arrived."""
    # Local import: reseller_bots pulls in the bot dispatcher.
    from app.services.reseller_bots import ShopBotUnavailable, open_notify_bot_for_user

    order_id, amount = int(order.id), format_toman(int(order.amount))
    card = NoticeCard("🧾 صورت‌حساب تغییر پلن", [
        NoticeRow("📦", "پلن جدید", plan_name), NoticeRow("💰", "مبلغ", amount),
        NoticeRow("📝", "علت", reason), NoticeRow("🔢", "سفارش", f"#{order_id}"),
    ], notes=["پلن سرویس بعد از پرداخت عوض می‌شود."])
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="💳 پرداخت", callback_data=f"pay:back:{order_id}"),
    ]])
    try:
        bot, should_close = await open_notify_bot_for_user(session, customer, shop_id=order.reseller_id)
        try:
            await send_notice_card(bot, int(customer.telegram_id), card, markup=markup)
        finally:
            if should_close:
                await bot.session.close()
    except (ShopBotUnavailable, TelegramAPIError, OSError):
        logger.warning("plan change invoice not delivered order=%s", order_id, exc_info=True)
        return to_fa_digits(f"صورت‌حساب #{order_id} ساخته شد ولی پیامش به مشتری نرسید؛ باید ربات را باز کند")
    return to_fa_digits(f"صورت‌حساب #{order_id} به مبلغ {amount} فرستاده شد؛ بعد از پرداخت، پلن عوض می‌شود")
