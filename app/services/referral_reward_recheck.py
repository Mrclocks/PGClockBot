"""Check again, right before a referral reward is paid, that the purchase behind it still stands.

A void or a service cancellation cancels the pending reward in its own best-effort step after it
commits. When that step fails, the reward would still be paid once its wait passed. The payout job
therefore reads the current state of each due reward's order and services and does not trust that
the earlier step ran:

* the order is no longer delivered (a void moves it to ``cancelled``) or is gone: cancel the reward;
* a cancelled service's current period includes the order: cancel the reward, exactly as the
  cancellation itself would have;
* a cancellation of such a service is still being decided: keep the reward pending for a later run.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, OrderStatus, ReferralReward, UserService
from app.services.cancellation_refund import PURCHASE_REMARK_PREFIX, period_order_ids


@dataclass(slots=True)
class DueRewardCheck:
    cancel_ids: set[int] = field(default_factory=set)
    wait_ids: set[int] = field(default_factory=set)


async def _due_orders(session: AsyncSession, reward_ids: Sequence[int]) -> list[Any]:
    return list((await session.execute(
        select(ReferralReward.id, ReferralReward.order_id, Order.status, Order.service_id, Order.user_id)
        .join(Order, Order.id == ReferralReward.order_id, isouter=True)
        .where(ReferralReward.id.in_([int(reward_id) for reward_id in reward_ids]))
    )).all())


async def _services_under_cancellation(session: AsyncSession, rows: Sequence[Any]) -> list[UserService]:
    """The services of these orders that are cancelled or have a cancellation in progress."""
    if not rows:
        return []
    service_ids = {int(row.service_id) for row in rows if row.service_id is not None}
    remarks = {f"{PURCHASE_REMARK_PREFIX}{int(row.order_id)}" for row in rows}
    return list(await session.scalars(
        select(UserService).where(
            UserService.bot_user_id.in_({int(row.user_id) for row in rows}),
            or_(UserService.id.in_(service_ids), UserService.remark.in_(remarks)),
            or_(UserService.is_cancelled.is_(True), UserService.cancellation_pending.is_(True)),
        ).order_by(UserService.id)
    ))


async def check_due_rewards(session: AsyncSession, reward_ids: Sequence[int]) -> DueRewardCheck:
    """Which due rewards to cancel and which to keep waiting; the rest may be paid."""
    check = DueRewardCheck()
    if not reward_ids:
        return check
    rows = await _due_orders(session, reward_ids)
    standing = []
    for row in rows:
        if row.status == OrderStatus.DELIVERED.value:
            standing.append(row)
        else:
            check.cancel_ids.add(int(row.id))
    cancelled_orders: set[int] = set()
    deciding_orders: set[int] = set()
    # Usually empty: only services that are cancelled or being cancelled are read further.
    for service in await _services_under_cancellation(session, standing):
        period = set(await period_order_ids(session, service))
        (cancelled_orders if service.is_cancelled else deciding_orders).update(period)
    for row in standing:
        if int(row.order_id) in cancelled_orders:
            check.cancel_ids.add(int(row.id))
        elif int(row.order_id) in deciding_orders:
            check.wait_ids.add(int(row.id))
    return check
