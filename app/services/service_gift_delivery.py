"""Turn a service gift into a new service: a zero-amount order delivered the normal way.

Receiving a gift claims it atomically (``available`` -> ``applying``) and, in the same commit,
creates its paid zero-amount order (``reward_gift`` method, unique per gift). Only then is the panel
called, through ``deliver_order``: the shop's panel account, its volume ceiling and its PAYG charge
apply as for any sale. The order's outcome decides the gift's:

* delivered -> ``applied`` (linked to the new service);
* failed before the panel could create anything -> the order is cancelled, the gift is usable again;
* the panel may hold the account -> the order is listed under failed deliveries and the gift waits
  in ``review``. Staff settle the order; ``sync_service_gifts`` then moves the gift to match.

A gift is never delivered twice: a second tap finds it claimed, and staff cannot mark a service
gift by hand while its order is open.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import NoReturn

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, OrderStatus, Payment, PaymentStatus, Plan, RewardGrant
from app.services.db_safe import rollback_quiet
from app.services.gift_plans import GIFT_ORDER_METHOD, gift_order_note, gift_plan
from app.services.orders import (
    DeliveryAttempt,
    assert_plan_deliverable,
    deliver_order,
    hold_unknown_delivery_for_review,
    revert_failed_free_delivery,
)
from app.services.pasarguard import failure_text
from app.services.redact import user_safe_error
from app.services.referral_gift_settings import KIND_SERVICE
from app.services.reward_grant_apply import GiftInReview, assert_grant_usable
from app.services.reward_grants import GrantStatus, customer_grant

logger = logging.getLogger(__name__)

SERVICE_REVIEW_MESSAGE = (
    "پنل به ساخت سرویس هدیه پاسخ روشنی نداد؛ پشتیبانی آن را بررسی می‌کند. هدیه دوباره ساخته نمی‌شود."
)
RETRY_MESSAGE = "ساخت سرویس هدیه ممکن نشد؛ هدیه سر جایش است، کمی بعد دوباره تلاش کنید."
NOT_SERVICE = "این هدیه سرویس نیست"
SYNC_BATCH = 200
# An order closed without a service gives the gift back with at least this long to use it.
RETURN_GRACE = timedelta(days=3)
CLOSED_ORDER_STATUSES: tuple[str, ...] = (OrderStatus.CANCELLED.value, OrderStatus.REJECTED.value)


async def _claim(session: AsyncSession, grant: RewardGrant, plan: Plan, now: datetime) -> int:
    """Claim the gift and create its paid zero-amount order in one commit; returns the order id."""
    grant_id = int(grant.id)
    claimed = await session.execute(
        update(RewardGrant)
        .where(RewardGrant.id == grant_id, RewardGrant.status == str(GrantStatus.AVAILABLE),
               RewardGrant.expires_at > now)
        .values(status=str(GrantStatus.APPLYING), attempts=RewardGrant.attempts + 1, apply_started_at=now,
                review_note=None)
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:
        await session.rollback()
        raise ValueError("این هدیه دیگر قابل دریافت نیست")
    order = Order(
        user_id=int(grant.user_id), plan_id=int(plan.id), reseller_id=grant.shop_id, amount=0,
        discount_amount=max(int(plan.price or 0), 0), status=OrderStatus.PAID.value,
        payment_method=GIFT_ORDER_METHOD, note=gift_order_note(grant_id),
    )
    session.add(order)
    await session.flush()
    session.add(Payment(
        order_id=int(order.id), user_id=int(grant.user_id), amount=0, method=GIFT_ORDER_METHOD,
        status=PaymentStatus.APPROVED.value, review_note=f"reward gift {grant_id}",
    ))
    await session.execute(
        update(RewardGrant).where(RewardGrant.id == grant_id).values(order_id=int(order.id))
        .execution_options(synchronize_session=False)
    )
    order_id = int(order.id)
    await session.commit()
    return order_id


async def _settle(session: AsyncSession, grant_id: int, *, to: GrantStatus, **values: object) -> None:
    await session.execute(
        update(RewardGrant)
        .where(RewardGrant.id == int(grant_id), RewardGrant.status == str(GrantStatus.APPLYING))
        .values(status=str(to), **values)
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def _after_failure(session: AsyncSession, grant_id: int, order_id: int, attempt: DeliveryAttempt,
                         exc: Exception) -> NoReturn:
    """Settle the order the failed delivery left, move the gift to match, and raise for the customer."""
    await rollback_quiet(session)
    order = await session.get(Order, order_id, populate_existing=True)
    if attempt.panel_may_hold_account:
        # The stamp keeps the retry job and its automatic refund away: another create could
        # mint a second service, and a cancelled order would hand the gift back.
        await hold_unknown_delivery_for_review(session, order, error=failure_text(exc))
        logger.warning("service gift outcome unknown, sent to review grant=%s order=%s", grant_id, order_id)
        await _settle(session, grant_id, to=GrantStatus.REVIEW, review_note="نتیجهٔ ساخت سرویس روی پنل نامعلوم ماند")
        raise GiftInReview(SERVICE_REVIEW_MESSAGE) from None
    await revert_failed_free_delivery(session, order, reopen=False)
    await _settle(session, grant_id, to=GrantStatus.AVAILABLE, order_id=None, apply_started_at=None)
    if isinstance(exc, ValueError):
        raise ValueError(user_safe_error(exc, limit=190)) from None
    logger.warning("service gift not delivered grant=%s order=%s", grant_id, order_id, exc_info=exc)
    raise ValueError(RETRY_MESSAGE) from None


async def claim_service_gift(
    session: AsyncSession, *, user_id: int, shop_id: int | None, grant_id: int, now: datetime | None = None,
) -> Order:
    """Deliver the customer's service gift and return its delivered order.

    Raises ``GiftInReview`` when the panel outcome is unknown and ``ValueError`` (safe to show) for
    any refusal, after which the gift is usable again.
    """
    now = now or datetime.now(timezone.utc)
    grant = await customer_grant(session, user_id=user_id, shop_id=shop_id, grant_id=grant_id)
    if grant.kind != KIND_SERVICE:
        raise ValueError(NOT_SERVICE)
    if grant.status == GrantStatus.APPLIED and grant.order_id:
        delivered = await session.get(Order, int(grant.order_id))
        if delivered is not None:
            return delivered
    assert_grant_usable(grant, now)
    chosen = await gift_plan(session, grant.shop_id, int(grant.plan_id or 0))
    plan = await session.get(Plan, chosen.plan_id)
    await assert_plan_deliverable(session, grant.shop_id, plan)
    order_id = await _claim(session, grant, plan, now)
    attempt = DeliveryAttempt()
    try:
        order = await session.get(Order, order_id, populate_existing=True)
        delivered = await deliver_order(session, order, attempt=attempt)
    except Exception as exc:  # noqa: BLE001 - every failure settles the order and the gift, then re-raises
        await _after_failure(session, int(grant_id), order_id, attempt, exc)
    await _settle(session, int(grant_id), to=GrantStatus.APPLIED, target_service_id=delivered.service_id,
                  resolved_at=now)
    return delivered


async def sync_service_gifts(session: AsyncSession, *, now: datetime | None = None) -> int:
    """Move service gifts whose order staff or recovery settled; bounded and safe to run twice."""
    now = now or datetime.now(timezone.utc)
    rows = (await session.execute(
        select(RewardGrant.id, Order.status, Order.service_id)
        .join(Order, Order.id == RewardGrant.order_id)
        .where(
            RewardGrant.kind == KIND_SERVICE,
            RewardGrant.status.in_((str(GrantStatus.APPLYING), str(GrantStatus.REVIEW))),
            Order.status.in_((OrderStatus.DELIVERED.value, *CLOSED_ORDER_STATUSES)),
        )
        .order_by(RewardGrant.id)
        .limit(SYNC_BATCH)
    )).all()
    moved = 0
    for grant_id, order_status, service_id in rows:
        delivered = order_status == OrderStatus.DELIVERED.value
        values: dict[str, object] = (
            {"status": str(GrantStatus.APPLIED), "target_service_id": service_id, "resolved_at": now}
            if delivered else
            {"status": str(GrantStatus.AVAILABLE), "order_id": None, "apply_started_at": None, "review_note": None,
             "expires_at": func.greatest(RewardGrant.expires_at, now + RETURN_GRACE)}
        )
        result = await session.execute(
            update(RewardGrant)
            .where(RewardGrant.id == int(grant_id),
                   RewardGrant.status.in_((str(GrantStatus.APPLYING), str(GrantStatus.REVIEW))))
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        moved += int(result.rowcount or 0)
    await session.commit()
    return moved
