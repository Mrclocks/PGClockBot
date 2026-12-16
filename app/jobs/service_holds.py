"""Scheduler job: finish staff service-hold panel steps left half-done (turning off or back on)."""

from __future__ import annotations

import logging

from app.db.session import SessionLocal
from app.services.service_hold_runner import process_unfinished_holds

logger = logging.getLogger(__name__)


async def run_service_holds() -> None:
    """One pass; a failed pass is logged and retried on the next run."""
    try:
        async with SessionLocal() as session:
            await process_unfinished_holds(session)
    except Exception:  # noqa: BLE001 - background job of last resort; the rows keep their state
        logger.exception("service hold pass failed")
