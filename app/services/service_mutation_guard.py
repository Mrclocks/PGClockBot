"""Checks every path that changes a service's quota runs first: renewals, add-ons, reservations, gifts.

Kept apart from ``service_renewals`` so the gift and add-on engines can use them without importing
the order and renewal modules.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order

SERVICE_REMOVED_FROM_PANEL = (
    "این سرویس از پنل حذف شده است؛ تمدید یا افزایش آن ممکن نیست. برای بررسی با پشتیبانی تماس بگیرید."
)


def assert_service_on_panel(service: Any) -> None:
    """Refuse to sell a renewal or a pack for a service the panel confirmed it no longer has.

    The flag is set only after a clean 404 (see ``service_panel_presence``); taking money for it
    would only end in a paid order that can never be delivered.
    """
    if getattr(service, "panel_missing_at", None) is not None:
        raise ValueError(SERVICE_REMOVED_FROM_PANEL)


async def assert_service_quota_available(session: AsyncSession, service_id: int) -> None:
    # service_cancellations imports the cashback and refund modules, which reach the order module; avoid a cycle.
    from app.services.service_cancellations import lock_service_mutation

    await lock_service_mutation(session, service_id)
    query = select(Order.id).where(Order.service_id == service_id, Order.service_mutation_pending.is_(True))
    if await session.scalar(query.limit(1)) is not None:
        raise ValueError("تغییر سهمیهٔ قبلی این سرویس هنوز تعیین تکلیف نشده است؛ با پشتیبانی تماس بگیرید")
