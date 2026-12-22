"""Scheduler job: panel limits of families still unconfirmed, and children of stopped representatives."""

from __future__ import annotations

import logging

from app.db.session import SessionLocal
from app.services.pasarguard import get_pg
from app.services.representative_cascade import settle_children
from app.services.representative_limits import push_pending_limits

logger = logging.getLogger(__name__)


async def run_representative_families() -> None:
    """One pass; each half is independent and every row keeps its state for the next run."""
    try:
        await push_pending_limits(SessionLocal, get_pg())
    except Exception:
        logger.exception("representative limits pass failed")
    try:
        changed = await settle_children(SessionLocal)
    except Exception:
        logger.exception("representative cascade pass failed")
        return
    if changed:
        logger.info("sub-representatives settled with their parents: %s", changed)
