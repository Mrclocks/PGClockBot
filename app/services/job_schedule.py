"""Remember when slow jobs last finished, so restarts do not keep postponing them.

An interval job first runs one full interval after start. A service restarted more often than that never
runs its 6- and 24-hour jobs; with the last run stored, an overdue job runs soon after start instead.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import JobLastRun
from app.services.restore_review import job_held

logger = logging.getLogger(__name__)

SLOW_INTERVAL = timedelta(hours=1)
# Overdue jobs start a little after the service, one by one, not all in its first second.
CATCH_UP_DELAY = timedelta(minutes=3)
CATCH_UP_GAP = timedelta(seconds=30)

SessionFactory = Callable[[], AsyncSession]


async def load_last_runs(session: AsyncSession) -> dict[str, datetime]:
    return {job_id: finished for job_id, finished in await session.execute(select(JobLastRun.job_id, JobLastRun.finished_at))}


async def record_run(session: AsyncSession, job_id: str) -> None:
    upsert = insert(JobLastRun).values(job_id=job_id, finished_at=datetime.now(timezone.utc))
    await session.execute(upsert.on_conflict_do_update(
        index_elements=[JobLastRun.job_id], set_={"finished_at": upsert.excluded.finished_at},
    ))
    await session.commit()


def recorded(job_id: str, func: Callable[..., Awaitable[Any]], sessions: SessionFactory) -> Callable[..., Awaitable[Any]]:
    """``func``, with its finish time stored; a failure to store it never fails the job."""

    @functools.wraps(func)
    async def run(*args: Any, **kwargs: Any) -> Any:
        result = await func(*args, **kwargs)
        if job_held(job_id):
            return result  # skipped: a backup restore is running or its result waits for a review
        try:
            async with sessions() as session:
                await record_run(session, job_id)
        except (SQLAlchemyError, OSError):
            logger.warning("could not store the last run of job %s", job_id, exc_info=True)
        return result

    return run


def catch_up_times(
    intervals: Mapping[str, timedelta], last_runs: Mapping[str, datetime], *, now: datetime,
) -> dict[str, datetime]:
    """The next run of each slow job, counted from its last one; overdue ones start in a staggered row."""
    planned: dict[str, datetime] = {}
    overdue = 0
    for job_id, interval in intervals.items():
        last = last_runs.get(job_id)
        due = last + interval if last is not None else now
        earliest = now + CATCH_UP_DELAY + overdue * CATCH_UP_GAP
        if due <= earliest:
            due = earliest
            overdue += 1
        planned[job_id] = min(due, now + interval)
    return planned
