"""Which receipts still wait for a staff decision, and closing the ones that never can.

A receipt can change something only while it is a wallet top-up or its order can still be paid
(pending, awaiting a receipt, awaiting approval): exactly the orders ``approve_payment`` can claim.
Once the order is paid another way, delivered, rejected, cancelled or removed, approving the receipt
can only be refused. Left pending, such a receipt stayed in every receipt count and badge, and
counted against the customer's limit of receipts under review, while staff could not clear it by
reading or deleting its message.

The counts use ``decidable_receipt_clause`` so they are right at once; ``close_stale_receipts``
then closes those rows for good, so every staff copy of the review notice shows the outcome.
"""

from __future__ import annotations

import logging

from sqlalchemy import ColumnElement, and_, exists, func, not_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, OrderStatus, Payment, PaymentStatus

logger = logging.getLogger(__name__)

DECIDABLE_ORDER_STATUSES = (
    OrderStatus.PENDING.value,
    OrderStatus.AWAITING_RECEIPT.value,
    OrderStatus.AWAITING_APPROVAL.value,
)
STALE_RECEIPT_NOTE = "بسته‌شدن خودکار: سفارش این رسید دیگر منتظر پرداخت نیست (پرداخت‌شده، تحویل‌شده، ردشده یا لغوشده)"
ORDER_CLOSED_TEXT = "این سفارش دیگر منتظر پرداخت نیست؛ رسید آن بسته شد"
# A closed receipt's notice copies are edited afterwards, so keep each run small for Telegram limits.
SWEEP_BATCH = 50


def photo_receipt_clause() -> ColumnElement[bool]:
    """A receipt a person sent, not a gateway record.

    Gateway, Stars and automatic card payments write a ``kind:ref`` marker into ``receipt_file_id`` when
    the checkout opens, before anything is paid; a Telegram file id never contains a colon. A paid
    gateway payment settles itself or goes to the gateway review queue, so a marker is never a
    receipt for staff to read.
    """
    return not_(Payment.receipt_file_id.contains(":"))


def decidable_receipt_clause() -> ColumnElement[bool]:
    """A top-up, or an order payment whose order can still be paid. Needs Order outer-joined on the payment."""
    return or_(Payment.is_wallet_topup.is_(True), Order.status.in_(DECIDABLE_ORDER_STATUSES))


def _order_is_decidable() -> ColumnElement[bool]:
    return exists(
        select(Order.id).where(Order.id == Payment.order_id, Order.status.in_(DECIDABLE_ORDER_STATUSES))
    )


def _stale_receipt_clause() -> ColumnElement[bool]:
    """A pending photo receipt of an order that can no longer be paid (or no longer exists).

    Gateway records (``photo_receipt_clause``) are left to their own flows.
    """
    return and_(
        Payment.status == PaymentStatus.PENDING.value,
        Payment.receipt_file_id.is_not(None),
        photo_receipt_clause(),
        Payment.is_wallet_topup.is_(False),
        not_(_order_is_decidable()),
    )


async def close_stale_receipts(session: AsyncSession, *, limit: int = SWEEP_BATCH) -> list[int]:
    """Reject up to ``limit`` stale receipts in one atomic statement and commit; their ids.

    The staleness test is part of the UPDATE, so a receipt whose order is reopened or paid between
    runs is never touched, and running twice closes nothing more. Customers are not notified: the
    order's own outcome already reached them.
    """
    batch = select(Payment.id).where(_stale_receipt_clause()).order_by(Payment.id).limit(int(limit))
    closed = await session.execute(
        update(Payment)
        .where(Payment.id.in_(batch.scalar_subquery()), _stale_receipt_clause())
        .values(
            status=PaymentStatus.REJECTED.value,
            review_note=func.coalesce(func.nullif(Payment.review_note, ""), STALE_RECEIPT_NOTE),
        )
        .returning(Payment.id)
        .execution_options(synchronize_session=False)
    )
    ids = sorted(int(pid) for pid in closed.scalars().all())
    await session.commit()
    if ids:
        logger.info("closed %s stale receipts ids=%s", len(ids), ids)
    return ids
