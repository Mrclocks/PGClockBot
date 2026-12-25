"""Status claims that keep an order and its payments in step when two requests meet on one order.

Each function changes rows in the caller's transaction and commits nothing.
"""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, OrderStatus, Payment, PaymentStatus
from app.services.open_psp_checkouts import open_psp_checkouts

SUPERSEDED_NOTE = "superseded by approved payment"


async def close_unpaid_payments(session: AsyncSession, order_id: int) -> None:
    """Close the pending payments of an order the wallet just paid.

    A gateway checkout whose link may still be paid stays open: its settlement needs the row.
    """
    pending = await session.scalars(
        select(Payment.id).where(Payment.order_id == order_id, Payment.status == PaymentStatus.PENDING.value)
    )
    payment_ids = [int(payment_id) for payment_id in pending]
    checkouts = await open_psp_checkouts(session, payment_ids)
    closable = [payment_id for payment_id in payment_ids if payment_id not in checkouts]
    if not closable:
        return
    await session.execute(
        update(Payment)
        .where(Payment.id.in_(closable), Payment.status == PaymentStatus.PENDING.value)
        .values(status=PaymentStatus.REJECTED.value, review_note=SUPERSEDED_NOTE)
        .execution_options(synchronize_session=False)
    )


async def reopen_undelivered_order(session: AsyncSession, order_id: int, *, payment_id: int | None) -> bool:
    """Take a paid order back to pending after the delivery paid by ``payment_id`` failed.

    False when another request delivers it, has delivered it, or paid it again meanwhile: the
    order and its money belong to that request then.
    """
    paid_again = select(Payment.id).where(
        Payment.order_id == order_id, Payment.status == PaymentStatus.APPROVED.value
    )
    if payment_id is not None:
        paid_again = paid_again.where(Payment.id != payment_id)
    with session.no_autoflush:
        reopened = await session.execute(
            update(Order)
            .where(
                Order.id == order_id,
                Order.status == OrderStatus.PAID.value,
                Order.service_mutation_pending.is_(False),
                ~paid_again.exists(),
            )
            .values(status=OrderStatus.PENDING.value)
            .execution_options(synchronize_session=False)
        )
    return reopened.rowcount == 1
