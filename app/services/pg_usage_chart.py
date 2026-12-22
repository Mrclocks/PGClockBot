"""Daily traffic of one PasarGuard user, node or admin for the last 7 and 30 days.

One read of 60 daily sums, at most, serves both ranges and the comparison with the days before. It is made only when
the chart is opened, and the panel read cache answers a repeated opening.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.dashboard_trend import TEHRAN, _day_starts, _labels
from app.services.finance_charts import CHART_RANGES, LONGEST, Series, day_series
from app.services.formatting import parse_expire
from app.services.pg_admin_visibility import AdminScope, admin_in_scope
from app.services.pg_role_ceiling import load_creator_ceiling

HISTORY_DAYS = LONGEST * 2
TRAFFIC_FIELDS = ("total_traffic", "uplink", "downlink")
ADMIN_OUT_OF_SCOPE = "این ادمین خارج از دسترسی شماست"


def usage_query(now: datetime | None = None) -> dict[str, str]:
    """Daily sums since Tehran midnight 60 days back; PasarGuard cuts its days in the zone of ``start``."""
    start = _day_starts(HISTORY_DAYS, now=now)[0].astimezone(TEHRAN)
    return {"period": "day", "start": start.isoformat()}


async def read_admin_usage(session: AsyncSession, client: Any, username: str) -> Any:
    """The answer for one admin the connected account may see; ``ValueError`` for any other."""
    ceiling = await load_creator_ceiling(client)
    scope = AdminScope(sees_every_admin=ceiling.is_owner, viewer_username=ceiling.username)
    if not await admin_in_scope(session, scope, username.strip().lower()):
        raise ValueError(ADMIN_OUT_OF_SCOPE)
    return await client.get_admin_usage(username, **usage_query())


def _points(answer: Any) -> list[Mapping[str, Any]]:
    """Every daily point of the answer: a list, or lists keyed by node."""
    stats = answer.get("stats") if isinstance(answer, Mapping) else answer
    groups = stats.values() if isinstance(stats, Mapping) else [stats]
    return [point for group in groups if isinstance(group, list) for point in group if isinstance(point, Mapping)]


def usage_charts(answer: Any, now: datetime | None = None) -> dict[int, Series]:
    """The 7 and 30 day series in bytes; a day without traffic is zero."""
    today = (now or datetime.now(TEHRAN)).astimezone(TEHRAN).date()
    per_day = dict.fromkeys((today - timedelta(days=back) for back in range(HISTORY_DAYS - 1, -1, -1)), 0)
    for point in _points(answer):
        started = parse_expire(point.get("period_start"))
        day = started.astimezone(TEHRAN).date() if started else None
        if day in per_day:
            per_day[day] += sum(max(0, int(point.get(field) or 0)) for field in TRAFFIC_FIELDS)
    values, labels = list(per_day.values()), _labels(LONGEST, now=now)
    return {days: day_series(values, [0] * len(values), days, labels) for days in CHART_RANGES}
