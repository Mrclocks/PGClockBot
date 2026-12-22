"""Orchestration: move the open bulk change of panel users forward (see ``pg_bulk_runner``)."""

from __future__ import annotations

import logging

from sqlalchemy.exc import SQLAlchemyError

from app.db.session import SessionLocal
from app.services.pasarguard import get_pg
from app.services.pg_bulk_runner import run_open_job

logger = logging.getLogger(__name__)


async def run_pg_bulk_changes() -> None:
    """APScheduler entry: a bounded number of steps, one query when no job is open; never raises."""
    try:
        await run_open_job(SessionLocal, get_pg())
    except SQLAlchemyError:
        logger.warning("bulk change of panel users failed; will retry", exc_info=True)
