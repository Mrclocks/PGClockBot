"""The record of a representative's package changes, and the one it has chosen for its next period.

A change is written in the transaction that charges and applies it, so the owner's report never misses
or invents one. Any renewal or change closes a choice that was still waiting, in that same transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PackageChange, PgAdminSubscription, ResellerPlan, ResellerProfile
from app.services.package_relations import RELATION_CURRENT, RELATION_OTHER, package_relation
from app.services.shop_ended import STATUS_REVOKED

SCHEDULED, DONE, CANCELLED, FAILED = "scheduled", "done", "cancelled", "failed"
WAY_DIFFERENCE, WAY_FRESH = "difference", "fresh"
WAY_NEXT_PERIOD = "next_period"
WAY_RENEWAL = "renewal"
# Another plan with a whole new period, as a way beside the three above.
WAY_RENEW = "renew"
NAME_LENGTH = 128

SCHEDULE_GONE = "این تغییر پلن دیگر در انتظار نیست؛ صفحه را دوباره باز کنید"


@dataclass(frozen=True, slots=True)
class ScheduledTerms:
    """A waiting choice being applied, and the most its owner agreed to pay for it."""

    change_id: int
    at_most: int


@dataclass(slots=True)
class ChangeMark:
    """What ``record_change`` wrote, so a change the panel refused can be taken back."""

    added: PackageChange | None = None
    closed_id: int | None = None


def direction_of(current: ResellerPlan | None, target: ResellerPlan) -> str:
    relation = package_relation(current, target)
    return RELATION_OTHER if relation == RELATION_CURRENT else relation


async def open_change(session: AsyncSession, sub: PgAdminSubscription | None) -> PackageChange | None:
    """The package this subscription moves to in its next period."""
    if sub is None:
        return None
    return await session.scalar(
        select(PackageChange).where(PackageChange.subscription_id == int(sub.id), PackageChange.status == SCHEDULED)
    )


async def waiting_for(session: AsyncSession, plan_id: int) -> int:
    """How many representatives have chosen this package for their next period."""
    return int(await session.scalar(
        select(func.count(PackageChange.id))
        .join(PgAdminSubscription, PgAdminSubscription.id == PackageChange.subscription_id)
        .where(
            PackageChange.to_plan_id == int(plan_id), PackageChange.status == SCHEDULED,
            PgAdminSubscription.access_status != STATUS_REVOKED,
        )
    ) or 0)


async def move_state(session: AsyncSession, change_id: int, *, expected: str, status: str, **values) -> bool:
    """Atomically take a change from ``expected`` to ``status``; False when somebody was first."""
    finished = None if status == SCHEDULED else datetime.now(timezone.utc)
    result = await session.execute(
        update(PackageChange).where(PackageChange.id == int(change_id), PackageChange.status == expected)
        .values(status=status, finished_at=finished, **values)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def new_change(
    session: AsyncSession, sub: PgAdminSubscription, *, from_plan_id: int | None, target: ResellerPlan, way: str, amount: int
) -> PackageChange:
    """An unsaved row that names both packages as they are now."""
    current = await session.get(ResellerPlan, int(from_plan_id)) if from_plan_id else None
    shop_id = await session.scalar(
        select(ResellerProfile.user_id).where(ResellerProfile.pg_admin_username == sub.pg_username).limit(1)
    )
    return PackageChange(
        subscription_id=int(sub.id), shop_id=shop_id, pg_username=sub.pg_username,
        from_plan_id=int(current.id) if current is not None else None, to_plan_id=int(target.id),
        from_name=str(current.name or "")[:NAME_LENGTH] if current is not None else "",
        to_name=str(target.name or "")[:NAME_LENGTH],
        direction=direction_of(current, target), way=way, amount=max(0, int(amount)),
    )


async def record_change(
    session: AsyncSession, sub: PgAdminSubscription, *, from_plan_id: int | None, target: ResellerPlan, way: str,
    amount: int, scheduled: ScheduledTerms | None = None,
) -> ChangeMark:
    """Write a change, or only close the waiting choice when the package stays (the caller commits)."""
    if scheduled is not None:
        done = await move_state(
            session, scheduled.change_id, expected=SCHEDULED, status=DONE, amount=max(0, int(amount)), error=None
        )
        if not done:
            raise ValueError(SCHEDULE_GONE)
        return ChangeMark(closed_id=scheduled.change_id)
    mark = ChangeMark()
    waiting = await open_change(session, sub)
    if waiting is not None and await move_state(session, waiting.id, expected=SCHEDULED, status=CANCELLED):
        mark.closed_id = int(waiting.id)
    if from_plan_id is None or int(from_plan_id) != int(target.id):
        mark.added = await new_change(session, sub, from_plan_id=from_plan_id, target=target, way=way, amount=amount)
        mark.added.status, mark.added.finished_at = DONE, datetime.now(timezone.utc)
        session.add(mark.added)
    return mark


async def undo_change(session: AsyncSession, mark: ChangeMark) -> None:
    """Forget a change the panel refused; the choice it had closed waits again (the caller commits)."""
    if mark.added is not None:
        await session.delete(mark.added)
        await session.flush()
    if mark.closed_id is not None:
        for status in (CANCELLED, DONE):
            await move_state(session, mark.closed_id, expected=status, status=SCHEDULED)
