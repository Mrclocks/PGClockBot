"""A paid order's note that what it bought is applied, written in the transaction that applies it.

If the service stops before the order is closed, a retry reads the note: it closes the order instead of
applying it again or returning its money. ``delivered_at`` holds it, so a closed order keeps that time.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, OrderStatus

ORDER_MOVED = "این سفارش هم‌زمان بسته شد؛ چیزی اعمال نشد"


async def mark_order_applied(session: AsyncSession, order_id: int | None) -> None:
    """Note it (the caller commits); ``ValueError`` when the order was closed meanwhile. None is a wallet payment."""
    if order_id is None:
        return
    result = await session.execute(
        update(Order)
        .where(Order.id == int(order_id), Order.status == OrderStatus.DELIVERING.value, Order.delivered_at.is_(None))
        .values(delivered_at=datetime.now(timezone.utc))
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        raise ValueError(ORDER_MOVED)


async def unmark_order_applied(session: AsyncSession, order_id: int | None) -> None:
    """The panel refused, and the same transaction takes the change back."""
    if order_id is None:
        return
    await session.execute(
        update(Order).where(Order.id == int(order_id), Order.status == OrderStatus.DELIVERING.value)
        .values(delivered_at=None).execution_options(synchronize_session=False)
    )
