"""Put what the live database knew before a restore back on the restored rows.

Every step compares first and writes only where the restored row is older, so running it twice, or on
a backup that is newer than the facts, changes nothing. A row is only touched when it is provably the
same one (same id or name and the same creation time).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    DeliveryFailure,
    Order,
    Payment,
    PaymentStatus,
    PgAdminSubscription,
    PgBulkJob,
    ResellerPlan,
    ResellerProfile,
    UserService,
)
from app.services.restore_facts import FINISHED_WORK, PERIOD_FIELDS, FinishedWork, created_key

logger = logging.getLogger(__name__)

READ_BATCH = 1000
TIME_FIELDS = frozenset({
    "started_at", "expires_at", "expired_at", "last_renewed_at", "warn_sent_at", "updated_at",
})
BULK_STOPPED = "بعد از بازیابی بکاپ متوقف شد؛ ممکن است بخشی از آن قبلاً انجام شده باشد."


@dataclass(slots=True)
class Carried:
    """What was put back, for the owner to read."""

    periods: int = 0
    finished: int = 0
    newer_representatives: int = 0
    has_newer_services: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _decoded(name: str, value: Any) -> Any:
    return datetime.fromisoformat(value) if name in TIME_FIELDS and value else value


def _utc(moment: datetime | None) -> datetime:
    if moment is None:
        return datetime.max.replace(tzinfo=timezone.utc)  # No end date is the longest period.
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _is_newer(live: Mapping[str, Any], restored: PgAdminSubscription) -> bool:
    """The live period came after the restored one: a renewal, more time or more volume bought."""
    generations = int(live["renew_generation"] or 0) - int(restored.renew_generation or 0)
    if generations:
        return generations > 0
    ends = _utc(live["expires_at"]), _utc(restored.expires_at)
    if ends[0] != ends[1]:
        return ends[0] > ends[1]
    live_volume = int(live["base_gb"] or 0) + int(live["extra_gb_purchased"] or 0) + int(live["carried_gb"] or 0)
    live_users = int(live["base_users"] or 0) + int(live["extra_users_purchased"] or 0)
    return (live_volume, live_users) > (
        int(restored.base_gb or 0) + restored.added_gb,
        int(restored.base_users or 0) + int(restored.extra_users_purchased or 0),
    )


async def _carry_periods(session: AsyncSession, periods: Mapping[str, Mapping[str, Any]]) -> int:
    plans = set(await session.scalars(select(ResellerPlan.id)))
    rows = await session.scalars(select(PgAdminSubscription).where(PgAdminSubscription.pg_username.in_(list(periods))))
    carried = 0
    for restored in rows.all():
        saved = periods[restored.pg_username]
        live = {name: _decoded(name, saved.get(name)) for name in PERIOD_FIELDS}
        if saved.get("created") != created_key(restored.created_at) or not _is_newer(live, restored):
            continue
        if live["plan_id"] not in plans:
            live["plan_id"] = restored.plan_id
        for name, value in live.items():
            setattr(restored, name, value)
        carried += 1
    await session.commit()
    return carried


async def _reopened(session: AsyncSession, work: FinishedWork, finished: Mapping[tuple[int, int], str]) -> dict[str, list[int]]:
    """Restored rows still open although the panel already has their work, by the state they reached."""
    model, last, found = work.model, 0, {}
    while True:
        rows = (await session.execute(
            select(model.id, model.created_at).where(model.status.not_in(work.states), model.id > last)
            .order_by(model.id).limit(READ_BATCH)
        )).all()
        for row_id, created in rows:
            state = finished.get((int(row_id), created_key(created)))
            if state:
                found.setdefault(state, []).append(int(row_id))
        if len(rows) < READ_BATCH:
            return found
        last = int(rows[-1][0])


async def close_orders(session: AsyncSession, order_ids: list[int]) -> None:
    """Orders the panel already delivered: nothing may deliver, retry or approve them again. The caller commits."""
    options = {"synchronize_session": False}
    now = datetime.now(timezone.utc)
    await session.execute(
        update(Order).where(Order.id.in_(order_ids))
        .values(status="delivered", service_mutation_pending=False, delivered_at=func.coalesce(Order.delivered_at, now)),
        execution_options=options,
    )
    await session.execute(
        update(Payment).where(Payment.order_id.in_(order_ids), Payment.status == PaymentStatus.PENDING.value)
        .values(status=PaymentStatus.APPROVED.value), execution_options=options,
    )
    await session.execute(
        update(DeliveryFailure).where(DeliveryFailure.order_id.in_(order_ids), DeliveryFailure.resolved_at.is_(None))
        .values(resolved_at=now), execution_options=options,
    )


async def _carry_finished(session: AsyncSession, finished: Mapping[str, Mapping[str, list[list[int]]]]) -> int:
    total = 0
    for table, work in FINISHED_WORK.items():
        states = {(int(i), int(c)): state for state, rows in finished.get(table, {}).items() for i, c in rows}
        if not states:
            continue
        for state, ids in (await _reopened(session, work, states)).items():
            for start in range(0, len(ids), READ_BATCH):
                part = ids[start:start + READ_BATCH]
                if work.model is Order:
                    await close_orders(session, part)
                else:
                    await session.execute(
                        update(work.model).where(work.model.id.in_(part)).values(status=state),
                        execution_options={"synchronize_session": False},
                    )
            total += len(ids)
        await session.commit()
    return total


async def stop_bulk_changes(session: AsyncSession) -> int:
    """A bulk change would add its days or volume again to users who already got them."""
    result = await session.execute(
        update(PgBulkJob).where(PgBulkJob.status.in_(("listing", "running")))
        .values(status="stopped", stop_reason=BULK_STOPPED, finished_at=datetime.now(timezone.utc)),
        execution_options={"synchronize_session": False},
    )
    await session.commit()
    return int(result.rowcount or 0)


async def carry_facts(session: AsyncSession, facts: Mapping[str, Any] | None) -> Carried:
    await stop_bulk_changes(session)
    carried = Carried()
    if not facts:
        return carried
    carried.periods = await _carry_periods(session, facts.get("periods") or {})
    carried.finished = await _carry_finished(session, facts.get("finished") or {})
    known = {str(name).lower() for name in await session.scalars(select(ResellerProfile.pg_admin_username)) if name}
    carried.newer_representatives = sum(1 for name in facts.get("representatives") or [] if name.lower() not in known)
    newest = created_key(await session.scalar(select(func.max(UserService.created_at))))
    carried.has_newer_services = int(facts.get("newest_service") or 0) > newest
    logger.info("restore: carried %s periods and %s finished rows", carried.periods, carried.finished)
    return carried
