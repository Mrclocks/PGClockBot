"""What plan categories mean for renewals, as the plans page tells the shop.

A service renews only within its plan's category (renewal_category). A plan without a category puts
its services outside that rule: they renew onto any plan. The plans page warns about such plans while
the shop has categories, and deleting a category says how many plans and services lose theirs.
Counts are done in SQL, one grouped query per page whatever the number of plans or categories.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Plan, PlanCategory, ResellerPlan, UserService
from app.services.numbers import to_fa_digits
from app.services.plan_categories import AUDIENCE_RESELLERS, AUDIENCE_USERS, normalize_audience
from app.services.plan_category_board import PlanBoard


@dataclass(frozen=True, slots=True)
class UncategorizedPlansNotice:
    """Plans left without a category in a shop that has categories, and the services on them."""

    plan_count: int
    service_count: int

    @property
    def text(self) -> str:
        services = (
            f" و {to_fa_digits(self.service_count)} سرویس فعال روی آن‌هاست" if self.service_count else ""
        )
        return (
            f"{to_fa_digits(self.plan_count)} پلن بدون دسته است{services}. "
            "سرویسش با هر پلنی تمدید می‌شود؛ برای تمدید در دستهٔ خودش، دسته‌بندی کنید."
        )


def _live_services() -> ColumnElement[bool]:
    return UserService.is_cancelled.is_(False)


async def uncategorized_plans_notice(session: AsyncSession, board: PlanBoard | None) -> UncategorizedPlansNotice | None:
    """The warning for ``board``'s plans without a category; None when the shop has no categories or none is left out.

    ``board`` is built from the staff's own catalog, so its plan ids are already scoped to the shop.
    """
    if board is None or not board.has_categories or not board.other_plans:
        return None
    plan_ids = [int(plan.id) for plan in board.other_plans]
    service_count = await session.scalar(
        select(func.count(UserService.id)).where(UserService.plan_id.in_(plan_ids), _live_services())
    )
    return UncategorizedPlansNotice(plan_count=len(plan_ids), service_count=int(service_count or 0))


async def _category_counts(
    session: AsyncSession, category_ids: list[int], owner_reseller_id: int | None
) -> tuple[dict[int, int], dict[int, int]]:
    """(category id -> plans, category id -> live services) for one shop's categories."""
    owner = Plan.owner_reseller_id.is_(None) if owner_reseller_id is None else Plan.owner_reseller_id == owner_reseller_id
    in_shop = (Plan.category_id.in_(category_ids), owner)
    plans = dict((await session.execute(
        select(Plan.category_id, func.count(Plan.id)).where(*in_shop).group_by(Plan.category_id)
    )).all())
    services = dict((await session.execute(
        select(Plan.category_id, func.count(UserService.id))
        .join(UserService, UserService.plan_id == Plan.id)
        .where(*in_shop, _live_services())
        .group_by(Plan.category_id)
    )).all())
    return plans, services


def delete_confirm_text(name: str, *, plan_count: int, service_count: int) -> str:
    """The confirmation of deleting a user category, with what loses the category."""
    text = f"دستهٔ «{name}» حذف شود؟"
    if plan_count:
        text += f" {to_fa_digits(plan_count)} پلن آن بدون دسته می‌شود و در ربات زیر «سایر» می‌آید."
    if service_count:
        text += (
            f" {to_fa_digits(service_count)} سرویس این دسته از این پس با هر پلنی تمدید می‌شود، "
            "نه فقط با پلن‌های همین دسته."
        )
    return text


async def category_delete_confirms(
    session: AsyncSession, categories: Sequence[PlanCategory], *, owner_reseller_id: int | None
) -> dict[int, str]:
    """Delete confirmation per user category of one shop (``owner_reseller_id`` None: the platform catalog)."""
    own = [
        c for c in categories
        if normalize_audience(c.audience) == AUDIENCE_USERS
        and (c.owner_reseller_id is None if owner_reseller_id is None else c.owner_reseller_id == owner_reseller_id)
    ]
    if not own:
        return {}
    plans, services = await _category_counts(session, [int(c.id) for c in own], owner_reseller_id)
    return {
        int(c.id): delete_confirm_text(
            c.name, plan_count=int(plans.get(int(c.id), 0)), service_count=int(services.get(int(c.id), 0))
        )
        for c in own
    }


async def reseller_category_delete_confirms(session: AsyncSession, categories: Sequence[PlanCategory]) -> dict[int, str]:
    """Delete confirmation per category of the representatives' packages; renewals do not follow these."""
    own = [c for c in categories if normalize_audience(c.audience) == AUDIENCE_RESELLERS]
    if not own:
        return {}
    counts = dict((await session.execute(
        select(ResellerPlan.category_id, func.count(ResellerPlan.id))
        .where(ResellerPlan.category_id.in_([int(c.id) for c in own])).group_by(ResellerPlan.category_id)
    )).all())
    return {int(c.id): delete_confirm_text(c.name, plan_count=int(counts.get(int(c.id), 0)), service_count=0) for c in own}
