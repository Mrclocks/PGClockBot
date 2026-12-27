"""Telling a representative that the owner changed what its sales or usage cost."""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerProfile
from app.services.billing_alerts import notify_reseller
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_toman
from app.services.shop_payg_prices import PRICE_LABELS, package_rates, priced_fields, shop_prices
from app.services.staff_notice_card import NoticeCard, NoticeRow

logger = logging.getLogger(__name__)

_PRICE_ICONS = {"price_per_gb": "📊", "user_price": "👤", "unlimited_price": "♾"}


async def notify_price_change(session: AsyncSession, profile: ResellerProfile) -> None:
    """Send the prices now in force; the change is saved already, so a failed send is only logged."""
    try:
        package = await package_rates(session, profile)
        rates = (await shop_prices(session, int(profile.user_id))).over(package)
        rows = [
            NoticeRow(_PRICE_ICONS[name], PRICE_LABELS[name], format_toman(int(getattr(rates, name))))
            for name in priced_fields(package) if getattr(rates, name) is not None
        ]
        note = "مصرف قبل از این با نرخ قبلی حساب می‌شود." if rates.bills_usage else "از فروش بعدی حساب می‌شود."
        await notify_reseller(session, profile, NoticeCard("💱 نرخ شما تغییر کرد", rows, notes=[note]))
    except Exception:  # noqa: BLE001 - the price is saved; Telegram or the shop's bot may be unreachable
        logger.warning("price change notice failed reseller=%s", profile.user_id, exc_info=True)
        await rollback_quiet(session)
