"""Mini App home summary built from locally cached service quota, without panel calls.

The home screen opens on every Mini App launch, so it reads only ``UserService``
columns that ``sync_service_quota_cache`` keeps fresh whenever a live read happens.
Live usage stays on the services list and the service detail screen.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Plan, UserService
from app.services.formatting import is_on_hold_status, status_label_plain, time_remaining_label
from app.services.service_scope import shop_services_clause

ATTENTION_DAYS = 3
ATTENTION_LIMIT = 3
RECENT_LIMIT = 3
_ENDED_STATUSES = ("expired", "limited")


@dataclass(slots=True)
class ServiceGlance:
    """One service row on the home screen; ``days_left`` is None when unknown or unlimited."""

    id: int
    username: str
    display_name: str | None
    status: str | None
    status_fa: str
    days_left: int | None
    expires_at: str | None
    remaining_label: str
    is_cancelled: bool
    cancellation_pending: bool
    plan_name: str | None = None
    plan_days: int | None = None


@dataclass(slots=True)
class HomeSummary:
    """``primary`` is the service the home screen opens on: the running one that ends first."""

    service_count: int
    primary: ServiceGlance | None
    attention: list[ServiceGlance]
    recent: list[ServiceGlance]

    def payload(self) -> dict:
        return {
            "service_count": self.service_count,
            "primary": asdict(self.primary) if self.primary else None,
            "attention": [asdict(row) for row in self.attention],
            "recent": [asdict(row) for row in self.recent],
        }


def _as_utc(value: datetime) -> datetime:
    # Stored timestamps are UTC; a naive value (from Python code or a test) is read as UTC.
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _days_left(service: UserService, now: datetime) -> int | None:
    if service.quota_synced_at is None or service.quota_expire_at is None:
        return None
    seconds = (_as_utc(service.quota_expire_at) - now).total_seconds()
    return max(0, math.ceil(seconds / 86400))


def plan_days(plan: Plan | None) -> int | None:
    """The plan's length for «۱۲ از ۳۰ روز»; None without a plan or for a plan that never ends."""
    days = int(plan.duration_days or 0) if plan is not None else 0
    return days if days > 0 else None


async def _primary_service(session: AsyncSession, owned, now: datetime) -> UserService | None:
    """The running service that ends first; without a running one, the ended one that ended last."""
    ended = or_(
        UserService.quota_expire_at <= now,
        func.lower(UserService.quota_status).in_((*_ENDED_STATUSES, "disabled")),
    )
    running = await session.scalar(
        select(UserService)
        .where(owned, UserService.is_cancelled.is_(False), func.coalesce(ended, False).is_(False))
        .order_by(UserService.quota_expire_at.asc().nulls_last(), UserService.id.desc())
        .limit(1)
    )
    if running is not None:
        return running
    return await session.scalar(
        select(UserService)
        .where(owned)
        .order_by(UserService.is_cancelled, UserService.quota_expire_at.desc().nulls_last(), UserService.id.desc())
        .limit(1)
    )


async def _plans_of(session: AsyncSession, services: list[UserService]) -> dict[int, Plan]:
    ids = {int(row.plan_id) for row in services if row.plan_id}
    if not ids:
        return {}
    return {int(plan.id): plan for plan in await session.scalars(select(Plan).where(Plan.id.in_(ids)))}


def _glance(service: UserService, now: datetime, plan: Plan | None = None) -> ServiceGlance:
    status = (service.quota_status or "").strip() or None
    days = _days_left(service, now)
    synced = service.quota_synced_at is not None
    return ServiceGlance(
        id=int(service.id),
        username=service.pg_username or "",
        display_name=service.display_name or None,
        status=status,
        status_fa=status_label_plain(status) if status else "نامشخص",
        days_left=days,
        expires_at=_as_utc(service.quota_expire_at).isoformat() if days is not None else None,
        remaining_label=time_remaining_label(days_left=days, status=status)
        if synced or is_on_hold_status(status)
        else "—",
        is_cancelled=bool(service.is_cancelled),
        cancellation_pending=bool(service.cancellation_pending),
        plan_name=plan.name if plan is not None else None,
        plan_days=plan_days(plan),
    )


async def customer_home_summary(
    session: AsyncSession,
    user_id: int,
    *,
    shop_id: int | None = None,
    now: datetime | None = None,
) -> HomeSummary:
    """Service count, services ending soon (or already ended) and the newest services."""
    now = now or datetime.now(timezone.utc)
    owned = (UserService.bot_user_id == int(user_id)) & shop_services_clause(shop_id)
    count = int(
        await session.scalar(select(func.count()).select_from(UserService).where(owned)) or 0
    )
    if not count:
        return HomeSummary(service_count=0, primary=None, attention=[], recent=[])
    ending = or_(
        UserService.quota_expire_at <= now + timedelta(days=ATTENTION_DAYS),
        func.lower(UserService.quota_status).in_(_ENDED_STATUSES),
    )
    attention_query = (
        select(UserService)
        .where(
            owned,
            UserService.is_cancelled.is_(False),
            UserService.quota_synced_at.is_not(None),
            ending,
        )
        # Explicit "NULLS LAST": PostgreSQL sorts NULLs first in descending order.
        .order_by(
            UserService.quota_expire_at.is_(None),
            UserService.quota_expire_at.asc(),
            UserService.id.desc(),
        )
        .limit(ATTENTION_LIMIT)
    )
    recent_query = select(UserService).where(owned).order_by(UserService.id.desc()).limit(RECENT_LIMIT)
    attention_rows = list(await session.scalars(attention_query))
    recent_rows = list(await session.scalars(recent_query))
    primary = await _primary_service(session, owned, now)
    plans = await _plans_of(session, [*attention_rows, *recent_rows, *([primary] if primary else [])])

    def glance(row: UserService) -> ServiceGlance:
        return _glance(row, now, plans.get(int(row.plan_id)) if row.plan_id else None)

    return HomeSummary(
        service_count=count,
        primary=glance(primary) if primary else None,
        attention=[glance(row) for row in attention_rows],
        recent=[glance(row) for row in recent_rows],
    )
