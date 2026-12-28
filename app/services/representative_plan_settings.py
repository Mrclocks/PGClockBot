"""The owner's switches for how a representative changes its plan, and when its ending is announced.

They cover what the representative does itself. The owner's own change of a plan, an order that is already
paid and a choice that is already waiting for its period are not affected.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgAdminSubscription, ResellerPlan
from app.services.package_offers import period_is_running
from app.services.representative_plan_fields import (
    CHANGE_KEY,
    END_WARN_CHOICES,
    END_WARN_KEY,
    NEXT_KEY,
    REPRESENTATIVE_PLAN_DEFAULTS,
)
from app.services.users import get_setting, get_setting_values

CHANGE_OFF = "تغییر پلن وسط دوره فعال نیست؛ با پایان دوره می‌توانید پلن دیگری بگیرید"
NEXT_OFF = "انتخاب پلن برای دورهٔ بعد فعال نیست"
_ON = {"1", "true", "yes", "on"}


@dataclass(frozen=True, slots=True)
class PlanRules:
    may_change: bool
    may_choose_next: bool


async def plan_rules(session: AsyncSession) -> PlanRules:
    stored = await get_setting_values(session, {key: REPRESENTATIVE_PLAN_DEFAULTS[key] for key in (CHANGE_KEY, NEXT_KEY)})
    return PlanRules(stored[CHANGE_KEY].strip().lower() in _ON, stored[NEXT_KEY].strip().lower() in _ON)


def in_running_period(current: ResellerPlan | None, sub: PgAdminSubscription | None, now: datetime) -> bool:
    """Whether another plan would replace one that is still running; an ended one is simply bought again."""
    return current is not None and sub is not None and period_is_running(sub, now)


async def assert_may_change_plan(
    session: AsyncSession, *, current: ResellerPlan | None, target: ResellerPlan, sub: PgAdminSubscription | None,
    now: datetime,
) -> None:
    """Refuse another plan in the middle of a period while the owner keeps that off."""
    if current is not None and int(current.id) == int(target.id):
        return
    if in_running_period(current, sub, now) and not (await plan_rules(session)).may_change:
        raise ValueError(CHANGE_OFF)


async def end_warning_days(session: AsyncSession) -> int:
    """How many days before the end a representative is told; 0 means never."""
    default = REPRESENTATIVE_PLAN_DEFAULTS[END_WARN_KEY]
    raw = await get_setting(session, END_WARN_KEY, default)
    return int(raw if raw in dict(END_WARN_CHOICES) else default)
