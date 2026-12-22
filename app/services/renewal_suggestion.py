"""Which plan fits what the customer really used, offered on the renewal screen.

The usage of the current period (``service_period``) over the days it took gives a daily rate. That rate over the
length of the service's own plan, plus a margin, is what the next period needs. The suggestion is the cheapest plan
of the same category and the same number of days that covers it. There is none when the customer already has that
plan, when too few days have passed to judge, or when the panel cannot say how much was used.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, OrderStatus, UserService
from app.services.catalog_pricing import sale_price
from app.services.formatting import format_number, parse_expire
from app.services.renewal_category import may_renew_onto
from app.services.renewal_suggestion_settings import suggestion_enabled
from app.services.service_period import period_usage
from app.services.service_renewals import RenewalChoices

logger = logging.getLogger(__name__)

GIB = 1024**3
MIN_DAYS = 5
MARGIN = 1.1
# The renewal screen never waits longer than this for a hint.
READ_TIMEOUT_SECONDS = 3.0
NO_RESET = "no_reset"

ReadInfo = Callable[[UserService], Awaitable[dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class PlanSuggestion:
    plan: Any
    used_gb: float
    days: int

    @property
    def reason(self) -> str:
        return (
            f"💡 در {format_number(self.days)} روز این دوره حدود {format_number(max(1, round(self.used_gb)))} گیگ مصرف کرده‌اید؛ "
            f"با همین مصرف، پلن «{self.plan.name}» برای دورهٔ بعد کافی است."
        )


def _utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo:
        return value
    return value.replace(tzinfo=timezone.utc)


def used_days(start: datetime | None, *, now: datetime, ends: tuple[datetime | None, ...]) -> int | None:
    """Days the period was really in use: until now, its expiry, or the moment its volume ran out."""
    start = _utc(start)
    if start is None:
        return None
    stop = min([now, *(moment for moment in map(_utc, ends) if moment is not None and moment > start)])
    days = (stop - start).total_seconds() / 86400
    return round(days) if days >= MIN_DAYS else None


def suggest_plan(choices: RenewalChoices, *, used_gb: float, days: int) -> PlanSuggestion | None:
    """The cheapest sufficient plan like the current one; None when that is the current plan itself."""
    current = choices.current
    if current is None or not current.duration_days or used_gb <= 0 or days <= 0:
        return None
    needed = used_gb / days * int(current.duration_days) * MARGIN
    fitting = [
        plan for plan in choices.options
        if int(plan.duration_days or 0) == int(current.duration_days)
        and may_renew_onto(current, plan)
        and (not plan.data_limit_gb or float(plan.data_limit_gb) >= needed)
    ]
    if not fitting:
        return None
    # The current plan wins a tie, so nobody is sent to a plan that is not better for them.
    best = min(fitting, key=lambda plan: (sale_price(plan), int(plan.id) != int(current.id)))
    return None if int(best.id) == int(current.id) else PlanSuggestion(plan=best, used_gb=used_gb, days=days)


async def _period_start(session: AsyncSession, service: UserService) -> datetime | None:
    """When the current period began: the last delivered purchase or renewal, else the service's creation."""
    delivered = await session.scalar(
        select(func.max(func.coalesce(Order.delivered_at, Order.created_at))).where(
            Order.service_id == int(service.id),
            Order.status == OrderStatus.DELIVERED.value,
            or_(Order.note.is_(None), Order.note.not_like("svc_addon:%")),
        )
    )
    return delivered or service.created_at


async def renewal_suggestion(
    session: AsyncSession, service: UserService, choices: RenewalChoices, ui: Mapping[str, Any], *,
    read_info: ReadInfo, now: datetime | None = None,
) -> PlanSuggestion | None:
    """The suggestion for one renewal screen; a slow or failing panel only means no suggestion."""
    if not suggestion_enabled(ui) or choices.current is None:
        return None
    started = await _period_start(session, service)
    # No transaction stays open while the panel is asked.
    await session.commit()
    try:
        info = await asyncio.wait_for(read_info(service), timeout=READ_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        logger.debug("renewal suggestion skipped: panel slow service=%s", service.id)
        return None
    if not isinstance(info, dict) or info.get("error") or info.get("used_traffic") is None:
        return None
    if str(info.get("data_limit_reset_strategy") or NO_RESET) != NO_RESET:
        return None  # the panel zeroes the counter on its own, so it does not cover the whole period
    used, _limit = period_usage(
        service, float(info["used_traffic"]), float(info.get("data_limit") or 0), info.get("lifetime_used_traffic")
    )
    days = used_days(
        started, now=now or datetime.now(timezone.utc),
        ends=(parse_expire(info.get("expire")), service.volume_exhausted_at),
    )
    return suggest_plan(choices, used_gb=used / GIB, days=days) if days else None
