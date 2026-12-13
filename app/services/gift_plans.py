"""Which plan a gift service may be, and how a gift's zero-amount order is recognised.

A gift service is a new service of one of the shop's own active, non-trial plans. The plan is
checked when staff choose it, again when the gift is issued (its name is kept on the gift) and
once more when the customer receives it, so a plan disabled in between is never delivered. This
module imports only models, so the reward sources (club, wheel, invites, cashback) and the order
code can all use it without an import cycle.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, PaymentMethod, Plan

GIFT_ORDER_METHOD = PaymentMethod.REWARD_GIFT.value
GIFT_ORDER_NOTE_PREFIX = "gift:"
PLAN_UNAVAILABLE = "پلن این هدیه فعلاً در دسترس نیست"
CHOICES_LIMIT = 200
PLAN_ID_MAX = 2**31 - 1


@dataclass(frozen=True, slots=True)
class GiftPlan:
    plan_id: int
    name: str


def is_gift_order(order: Order | None) -> bool:
    """A zero-amount order that delivers a gift: it earns no points, cashback or invite gift."""
    return (getattr(order, "payment_method", None) or "") == GIFT_ORDER_METHOD


def not_gift_order() -> ColumnElement[bool]:
    """Order filter for "has the customer bought before": a gift service is not a purchase."""
    return or_(Order.payment_method.is_(None), Order.payment_method != GIFT_ORDER_METHOD)


def gift_order_note(grant_id: int) -> str:
    return f"{GIFT_ORDER_NOTE_PREFIX}{int(grant_id)}"


def _own_plan_clause(shop_id: int | None):
    return Plan.owner_reseller_id.is_(None) if shop_id is None else Plan.owner_reseller_id == int(shop_id)


def _plan_name(plan: Plan) -> str:
    return (str(plan.name or "").strip() or f"#{int(plan.id)}")[:128]


async def gift_plan(session: AsyncSession, shop_id: int | None, plan_id: object) -> GiftPlan:
    """The shop's plan ``plan_id`` when it can be given now; raises ``ValueError`` otherwise."""
    if isinstance(plan_id, bool) or not isinstance(plan_id, int) or not 0 < plan_id <= PLAN_ID_MAX:
        raise ValueError(PLAN_UNAVAILABLE)
    plan = await session.scalar(
        select(Plan).where(
            Plan.id == plan_id, _own_plan_clause(shop_id), Plan.is_active.is_(True), Plan.is_trial.is_(False),
        )
    )
    if plan is None:
        raise ValueError(PLAN_UNAVAILABLE)
    return GiftPlan(int(plan.id), _plan_name(plan))


async def gift_plan_choices(session: AsyncSession, shop_id: int | None) -> list[GiftPlan]:
    """The shop's plans staff may choose for a gift service, in catalog order."""
    rows = await session.execute(
        select(Plan.id, Plan.name)
        .where(_own_plan_clause(shop_id), Plan.is_active.is_(True), Plan.is_trial.is_(False))
        .order_by(Plan.sort_order, Plan.id)
        .limit(CHOICES_LIMIT)
    )
    return [GiftPlan(int(pid), (str(name or "").strip() or f"#{pid}")[:128]) for pid, name in rows.all()]


async def gift_plan_names(session: AsyncSession, plan_ids: set[int]) -> dict[int, str]:
    """Names of the given plans for display, in one query; unknown ids are left out."""
    if not plan_ids:
        return {}
    rows = await session.execute(select(Plan.id, Plan.name).where(Plan.id.in_(sorted(plan_ids))))
    return {int(pid): (str(name or "").strip() or f"#{pid}") for pid, name in rows.all()}


async def givable_plan_ids(session: AsyncSession, shop_id: int | None, plan_ids: set[int]) -> set[int]:
    """Which of ``plan_ids`` the shop can give now, in one query."""
    if not plan_ids:
        return set()
    rows = await session.scalars(
        select(Plan.id).where(
            Plan.id.in_(sorted(plan_ids)), _own_plan_clause(shop_id), Plan.is_active.is_(True),
            Plan.is_trial.is_(False),
        )
    )
    return {int(pid) for pid in rows.all()}
