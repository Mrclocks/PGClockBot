"""Paid orders nobody is working on: list them under failed deliveries for staff.

A crash between the approval and the delivery leaves an order paid with no record of a failure, so
neither the retry job nor the failed-delivery alert sees it. What the panel did for such an order is
not known, so it is only listed: nothing is created, repeated or refunded without a person.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import DateTime, Integer, bindparam, func, insert, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import DeliveryFailure, Order, OrderStatus, Payment, PaymentStatus
from app.services.delivery_recovery_policy import missing_delivery_clause

# Longer than any delivery attempt, so an order under way is never listed.
STRANDED_AFTER = timedelta(minutes=30)
STRANDED_BATCH = 100
STRANDED_ERROR = "پرداخت تأیید شده ولی تحویل ثبت نشده است؛ پیش از تلاش دوباره، سرویس را در پنل بررسی کنید"


async def list_stranded_orders(session: AsyncSession, *, now: datetime, limit: int = STRANDED_BATCH) -> int:
    """Record paid orders without a delivery and without any failure row; returns how many were added.

    One statement, so a run that overlaps another adds nothing twice. A row staff closed stays closed.
    """
    approved = (
        select(func.max(Payment.id))
        .where(
            Payment.order_id == Order.id,
            Payment.status == PaymentStatus.APPROVED.value,
            Payment.is_wallet_topup.is_(False),
        )
        .scalar_subquery()
    )
    at = bindparam("listed_at", now, type_=DateTime(timezone=True))
    stranded = (
        select(
            Order.id, approved, Order.reseller_id, literal(STRANDED_ERROR), literal(1, Integer),
            literal(0, Integer), at, at,
        )
        .where(
            Order.status.in_((OrderStatus.PAID.value, OrderStatus.DELIVERING.value)),
            missing_delivery_clause(),
            Order.updated_at <= now - STRANDED_AFTER,
            approved.is_not(None),
            ~select(DeliveryFailure.id).where(DeliveryFailure.order_id == Order.id).exists(),
        )
        .order_by(Order.id)
        .limit(limit)
        .with_for_update(of=Order, skip_locked=True)
    )
    result = await session.execute(insert(DeliveryFailure).from_select(
        ["order_id", "payment_id", "reseller_id", "error", "attempts", "auto_attempts",
         "last_attempt_at", "auto_retry_stopped_at"],
        stranded,
    ))
    await session.commit()
    return int(result.rowcount or 0)
