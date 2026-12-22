"""Scheduler job: tell the owner when a PasarGuard node goes down or comes back."""

from __future__ import annotations

import logging

from app.db.session import SessionLocal
from app.services.pg_node_alerts import check_nodes

logger = logging.getLogger(__name__)


async def run_pg_node_alerts() -> None:
    """APScheduler entry: one check, never raise out of the job."""
    try:
        async with SessionLocal() as session:
            await check_nodes(session)
    except Exception:
        logger.warning("PasarGuard node alert job failed", exc_info=True)
