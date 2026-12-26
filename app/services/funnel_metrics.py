"""Purchase funnel: record a customer's step and summarise the steps for a shop."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import pairwise

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    FunnelEvent,
    Order,
    OrderStatus,
)
from app.services.demo_users import non_demo_customer

logger = logging.getLogger(__name__)


FUNNEL_STEPS = (
    "shop_open",
    "plan_view",
    "pay_start",
    "receipt",
    "delivered",
)
FUNNEL_LABELS = {
    "shop_open": "فروشگاه را باز کرد", "plan_view": "پلن دید", "pay_start": "رفت برای پرداخت",
    "receipt": "رسید فرستاد", "delivered": "سرویس گرفت",
}


async def record_funnel_event(
    session: AsyncSession,
    *,
    step: str,
    user_id: int | None = None,
    reseller_id: int | None = None,
    plan_id: int | None = None,
    order_id: int | None = None,
    idempotency_key: str | None = None,
) -> None:
    step = (step or "").strip()
    if step not in FUNNEL_STEPS:
        return
    key = (idempotency_key or "").strip()
    if not key:
        key = f"{step}:{user_id or 0}:{plan_id or 0}:{order_id or 0}:{int(datetime.now(timezone.utc).timestamp())}"
    existing = (
        await session.execute(select(FunnelEvent.id).where(FunnelEvent.idempotency_key == key))
    ).scalar_one_or_none()
    if existing:
        return
    session.add(
        FunnelEvent(
            step=step,
            user_id=int(user_id) if user_id else None,
            reseller_id=int(reseller_id) if reseller_id else None,
            plan_id=int(plan_id) if plan_id else None,
            order_id=int(order_id) if order_id else None,
            idempotency_key=key[:128],
        )
    )
    try:
        # A savepoint, so a lost race on the unique key leaves the caller's transaction alone.
        async with session.begin_nested():
            await session.flush()
    except IntegrityError:
        logger.debug("funnel event %s already recorded", key, exc_info=True)


async def funnel_summary(
    session: AsyncSession,
    *,
    reseller_id: int | None = None,
    days: int = 7,
    window: tuple[datetime, datetime] | None = None,
) -> dict[str, int]:
    """Step counts for the behavior panel: the last ``days`` days, or the half-open ``window``."""
    since, until = window or (datetime.now(timezone.utc) - timedelta(days=max(1, min(90, days))), None)
    q = select(FunnelEvent.step, func.count()).where(
        FunnelEvent.created_at >= since, non_demo_customer(FunnelEvent.user_id),
    )
    if until is not None:
        q = q.where(FunnelEvent.created_at < until)
    if reseller_id is None:
        q = q.where(FunnelEvent.reseller_id.is_(None))
    else:
        q = q.where(FunnelEvent.reseller_id == int(reseller_id))
    q = q.group_by(FunnelEvent.step)
    rows = (await session.execute(q)).all()
    out: dict[str, int] = {s: 0 for s in FUNNEL_STEPS}
    for step, cnt in rows:
        if step in out:
            out[step] = int(cnt or 0)
    # Fallback derive from orders when funnel empty
    if not any(out.values()):
        oq = select(Order.status, func.count()).where(
            Order.created_at >= since, non_demo_customer(Order.user_id),
        )
        if until is not None:
            oq = oq.where(Order.created_at < until)
        if reseller_id is None:
            oq = oq.where(Order.reseller_id.is_(None))
        else:
            oq = oq.where(Order.reseller_id == int(reseller_id))
        oq = oq.group_by(Order.status)
        for st, cnt in (await session.execute(oq)).all():
            n = int(cnt or 0)
            if st in {
                OrderStatus.PENDING.value,
                OrderStatus.AWAITING_RECEIPT.value,
                OrderStatus.AWAITING_APPROVAL.value,
                OrderStatus.PAID.value,
                OrderStatus.DELIVERING.value,
                OrderStatus.DELIVERED.value,
            }:
                out["pay_start"] += n
            if st in {
                OrderStatus.AWAITING_APPROVAL.value,
                OrderStatus.PAID.value,
                OrderStatus.DELIVERING.value,
                OrderStatus.DELIVERED.value,
            }:
                out["receipt"] += n
            if st == OrderStatus.DELIVERED.value:
                out["delivered"] += n
    return out


@dataclass(frozen=True, slots=True)
class FunnelStep:
    """One bar of the drawn funnel; ``share`` is its part of the widest step in percent."""

    label: str
    count: int
    share: int


@dataclass(frozen=True, slots=True)
class FunnelDrop:
    """Where most people were lost between two steps that follow each other."""

    before: str
    after: str
    lost: int


def funnel_steps(counts: Mapping[str, int]) -> list[FunnelStep]:
    """The steps of ``funnel_summary`` as bars. A step can outnumber the first one, since a purchase may start in the bot."""
    widest = max((int(counts.get(key) or 0) for key in FUNNEL_STEPS), default=0)
    return [
        FunnelStep(label=FUNNEL_LABELS[key], count=count, share=round(count * 100 / widest) if widest else 0)
        for key in FUNNEL_STEPS
        for count in (int(counts.get(key) or 0),)
    ]


def biggest_drop(steps: Sequence[FunnelStep]) -> FunnelDrop | None:
    """The pair of neighbouring steps that loses the most people, if any does."""
    drops = [FunnelDrop(a.label, b.label, a.count - b.count) for a, b in pairwise(steps)]
    worst = max(drops, key=lambda drop: drop.lost, default=None)
    return worst if worst and worst.lost > 0 else None
