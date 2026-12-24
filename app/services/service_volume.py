"""Volume of a service's current period from the database: how much was bought and how much is left.

The usage comes from the activity sweep (service_activity.py). It is used only while it is fresh and was measured
against the limit the service has now; otherwise the total alone is known and nothing is guessed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.db.models import UserService

_GB = 1024**3


@dataclass(frozen=True, slots=True)
class ServiceVolume:
    total: int | None = None
    left: int | None = None
    is_unlimited: bool = False


def _plan_total(service: UserService) -> ServiceVolume:
    """Before the panel reported anything, the plan that was bought is all there is to go by."""
    plan = service.plan
    if plan is None:
        return ServiceVolume()
    gigabytes = float(plan.data_limit_gb or 0)
    return ServiceVolume(total=int(gigabytes * _GB)) if gigabytes > 0 else ServiceVolume(is_unlimited=True)


def _is_fresh(moment: datetime | None, now: datetime, fresh_for: timedelta) -> bool:
    if moment is None:
        return False
    aware = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return now - aware <= fresh_for


def service_volume(service: UserService, *, now: datetime, fresh_for: timedelta) -> ServiceVolume:
    if service.quota_synced_at is None:
        return _plan_total(service)
    limit = int(service.quota_data_limit_bytes or 0)
    if limit <= 0:
        return ServiceVolume(is_unlimited=True)
    # A renewal adds to the lifetime limit; the period starts at the stored usage (service_period.py).
    start = int(service.period_used_baseline_bytes or 0)
    total = limit - start if 0 < start < limit else limit
    measured, used = service.activity_limit_bytes, service.activity_used_bytes
    if used is None or measured not in (total, limit) or not _is_fresh(service.activity_synced_at, now, fresh_for):
        return ServiceVolume(total=total)
    return ServiceVolume(total=int(measured), left=max(0, int(measured) - int(used)))
