"""Messages about a package change the platform owner made: to the representative and to the owner."""

from __future__ import annotations

import logging

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, ResellerProfile
from app.services.billing_alerts import notify_reseller
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_expire_short, format_toman
from app.services.reseller_purchase_notify import warn_owner_about_package
from app.services.staff_notice_card import NoticeCard, NoticeRow

logger = logging.getLogger(__name__)


async def send_invoice(session: AsyncSession, profile: ResellerProfile, order: Order, *, plan_name: str, title: str) -> bool:
    """The invoice with its payment button; False when Telegram did not take it."""
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="💳 پرداخت", callback_data=f"pay:back:{int(order.id)}"),
    ]])
    card = NoticeCard("🧾 صورت‌حساب تغییر بسته", [
        NoticeRow("📦", "بستهٔ جدید", plan_name),
        NoticeRow("🔄", "نوع", title),
        NoticeRow("💰", "مبلغ", format_toman(int(order.amount))),
        NoticeRow("🔢", "سفارش", f"#{int(order.id)}"),
    ], notes=["بسته بعد از پرداخت عوض می‌شود. با تمدید یا خرید ظرفیت پیش از پرداخت، این صورت‌حساب باطل می‌شود."])
    try:
        return await notify_reseller(session, profile, card, markup=markup, from_platform=True)
    except Exception:  # noqa: BLE001 - the order exists either way; the owner is told it was not delivered
        logger.warning("package invoice not sent reseller=%s order=%s", profile.user_id, order.id, exc_info=True)
        await rollback_quiet(session)
        return False


async def tell_representative(session: AsyncSession, profile: ResellerProfile, result: dict) -> None:
    """The change is applied already, so a failed send is only logged."""
    rows = [NoticeRow("📦", "بستهٔ جدید", str(result["plan_name"]))]
    if result.get("amount"):
        rows.append(NoticeRow("💰", "از کیف پول", format_toman(int(result["amount"]))))
    if result.get("expires_at"):
        rows.append(NoticeRow("⏳", "پایان", format_expire_short(result["expires_at"])))
    try:
        await notify_reseller(session, profile, NoticeCard("🔄 بستهٔ شما عوض شد", rows))
    except Exception:  # noqa: BLE001 - Telegram or the shop's bot may be unreachable
        logger.warning("package change notice failed reseller=%s", profile.user_id, exc_info=True)
        await rollback_quiet(session)


async def report_problems(session: AsyncSession, user: BotUser, warnings: list[str]) -> None:
    """What a paid invoice left undone; nobody is on a page to read it."""
    if warnings:
        await warn_owner_about_package(session, buyer=user, warnings=warnings)
