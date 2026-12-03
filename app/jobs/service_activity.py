"""Periodic refresh of the cached connection and usage of services (see app/services/service_activity.py)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from app.db.session import SessionLocal
from app.services.pasarguard import get_pg
from app.services.service_activity import SWEEP_MINUTES, sweep_service_activity

logger = logging.getLogger(__name__)

__all__ = ["SWEEP_MINUTES", "run_service_activity"]

# Where the next run continues; a restart starts again from the first service.
_next_after_id = 0


async def run_service_activity() -> None:
    """Scheduler entry; a failed run keeps the cursor, so the same services are tried again next time."""
    global _next_after_id
    async with SessionLocal() as session:
        try:
            result = await sweep_service_activity(
                session, get_pg(), now=datetime.now(timezone.utc), after_id=_next_after_id
            )
        except Exception:
            await session.rollback()
            logger.exception("service activity sweep failed after id=%s", _next_after_id)
            return
    _next_after_id = result.next_after_id
    logger.debug("service activity sweep read %s services; next after id=%s", result.read, result.next_after_id)
