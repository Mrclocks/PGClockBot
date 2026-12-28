"""The application a customer already has open: what it is, and whether it can still be paid or given up."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, OrderStatus, ResellerApplication, ResellerApplicationStatus, ResellerPlan
from app.services.checkout_cancel import CUSTOMER_CANCEL_STATUSES, has_receipt_or_approval, is_customer_cancellable
from app.services.resellers import OPEN_APPLICATION_STATUSES, RENEWAL_APPLICATION, release_stale_pending_payment_apps


@dataclass(frozen=True, slots=True)
class OpenApplication:
    """``order_id`` is set only while the customer may still pay it; ``shop_id`` is the shop it was made to."""

    id: int
    shop_id: int | None
    is_renewal: bool
    plan_name: str
    created_at: datetime
    amount: int
    order_id: int | None
    may_cancel: bool


async def open_application(session: AsyncSession, user_id: int) -> OpenApplication | None:
    """The customer's open application; None when nothing keeps a new one from starting."""
    if await release_stale_pending_payment_apps(session, user_id=int(user_id)):
        await session.commit()
    row = (await session.execute(
        select(ResellerApplication, ResellerPlan.name, Order)
        .outerjoin(ResellerPlan, ResellerPlan.id == ResellerApplication.plan_id)
        .outerjoin(Order, Order.id == ResellerApplication.order_id)
        .where(ResellerApplication.user_id == int(user_id), ResellerApplication.status.in_(OPEN_APPLICATION_STATUSES))
        .order_by(ResellerApplication.id.desc()).limit(1)
    )).first()
    if row is None:
        return None
    application, plan_name, order = row
    is_unpaid = (
        application.status == ResellerApplicationStatus.PENDING_PAYMENT.value
        and order is not None and order.status in CUSTOMER_CANCEL_STATUSES
        and order.status != OrderStatus.REJECTED.value
        and not await has_receipt_or_approval(session, int(order.id))
    )
    return OpenApplication(
        id=int(application.id), shop_id=application.shop_id, is_renewal=application.kind == RENEWAL_APPLICATION,
        plan_name=str(application.agreed_name or plan_name or ""), created_at=application.created_at,
        amount=int(order.amount or 0) if order is not None else 0,
        order_id=int(order.id) if is_unpaid else None,
        may_cancel=is_unpaid and await is_customer_cancellable(session, int(order.id)),
    )
