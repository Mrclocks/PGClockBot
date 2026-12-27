"""The owner's report of package changes: how many moved up or down, what they paid, and what is chosen next."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, PackageChange, PgAdminSubscription
from app.services.package_changes import DONE, SCHEDULED
from app.services.package_relations import RELATION_DOWNGRADE, RELATION_LABELS, RELATION_UPGRADE
from app.services.shop_ended import STATUS_REVOKED

LIST_LIMIT = 100
PERIOD_DAYS = {"day": 1, "week": 7, "month": 30}
DEFAULT_PERIOD = "month"


@dataclass(frozen=True, slots=True)
class ChangeRow:
    shop_id: int | None
    shop_name: str
    from_name: str
    to_name: str
    direction: str
    amount: int
    # When it was done, or when the chosen package starts.
    at: datetime | None
    error: str | None = None

    @property
    def label(self) -> str:
        return RELATION_LABELS.get(self.direction, "")

    @property
    def is_downgrade(self) -> bool:
        return self.direction == RELATION_DOWNGRADE


@dataclass(frozen=True, slots=True)
class ChangeReport:
    period: str
    upgrades: int
    downgrades: int
    total: int
    paid: int
    done: list[ChangeRow]
    waiting: list[ChangeRow]


def normalize_period(raw: str | None) -> str:
    return raw if raw in PERIOD_DAYS else DEFAULT_PERIOD


def _row(change: PackageChange, full_name: str | None, at: datetime | None) -> ChangeRow:
    return ChangeRow(
        shop_id=change.shop_id, shop_name=(full_name or "").strip() or change.pg_username, from_name=change.from_name,
        to_name=change.to_name, direction=change.direction, amount=int(change.amount or 0), at=at, error=change.error,
    )


async def package_change_report(session: AsyncSession, period: str, now: datetime | None = None) -> ChangeReport:
    since = (now or datetime.now(timezone.utc)) - timedelta(days=PERIOD_DAYS[period])
    in_period = (PackageChange.status == DONE, PackageChange.finished_at >= since)
    sums = {
        direction: (int(count), int(paid or 0))
        for direction, count, paid in (await session.execute(
            select(PackageChange.direction, func.count(PackageChange.id), func.sum(PackageChange.amount))
            .where(*in_period).group_by(PackageChange.direction)
        )).all()
    }
    done = (await session.execute(
        select(PackageChange, BotUser.full_name).outerjoin(BotUser, BotUser.id == PackageChange.shop_id)
        .where(*in_period).order_by(PackageChange.finished_at.desc(), PackageChange.id.desc()).limit(LIST_LIMIT)
    )).all()
    waiting = (await session.execute(
        select(PackageChange, BotUser.full_name, PgAdminSubscription.expires_at)
        .join(PgAdminSubscription, PgAdminSubscription.id == PackageChange.subscription_id)
        .outerjoin(BotUser, BotUser.id == PackageChange.shop_id)
        .where(PackageChange.status == SCHEDULED, PgAdminSubscription.access_status != STATUS_REVOKED)
        .order_by(PgAdminSubscription.expires_at, PackageChange.id).limit(LIST_LIMIT)
    )).all()
    return ChangeReport(
        period=period, upgrades=sums.get(RELATION_UPGRADE, (0, 0))[0], downgrades=sums.get(RELATION_DOWNGRADE, (0, 0))[0],
        total=sum(count for count, _paid in sums.values()), paid=sum(paid for _count, paid in sums.values()),
        done=[_row(change, name, change.finished_at) for change, name in done],
        waiting=[_row(change, name, ends) for change, name, ends in waiting],
    )
