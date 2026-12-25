"""Run work after the caller's transaction commits, so a network call never happens inside it.

The job starts as a background task once the outer transaction is saved, and is forgotten when that
transaction rolls back. It must read what it needs again in its own session, and something else
(a scheduler pass) must be able to finish it: a process that stops at that moment loses the task.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

Job = Callable[[], Coroutine[None, None, None]]

_JOBS_KEY = "after_commit_jobs"
_tasks: set[asyncio.Task[None]] = set()


def run_after_commit(session: AsyncSession, name: str, job: Job) -> None:
    """Start ``job`` when this transaction commits; one job per ``name`` in a transaction."""
    session.info.setdefault(_JOBS_KEY, {})[name] = job


async def _logged(name: str, job: Job) -> None:
    try:
        await job()
    except Exception:  # noqa: BLE001 - last resort of a background task; the scheduler repeats the work
        logger.exception("work after commit failed: %s", name)


@event.listens_for(Session, "after_commit")
def _start_jobs(session: Session) -> None:
    if session.in_nested_transaction():
        return  # only a savepoint was released; nothing is saved yet
    jobs = session.info.pop(_JOBS_KEY, {})
    for name, job in jobs.items():
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # no loop (sync tooling): the scheduler does it
        task = loop.create_task(_logged(name, job), name=name)
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)


@event.listens_for(Session, "after_rollback")
def _forget_jobs(session: Session) -> None:
    session.info.pop(_JOBS_KEY, None)
