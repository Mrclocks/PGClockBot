"""Periodic count of the volume every gated shop has committed."""

from __future__ import annotations

import logging

from app.db.session import SessionLocal
from app.services.volume_count import run_volume_count

logger = logging.getLogger(__name__)


async def run_volume_external_sync() -> None:
    """Scheduler entry; per-shop failures are logged in the service and keep the old count."""
    try:
        results = await run_volume_count(SessionLocal)
    except Exception:
        logger.exception("volume count batch failed")
        return
    failed = [r.shop_id for r in results if r.error is not None]
    if failed:
        logger.warning("volume count: %s of %s shops kept their last count: %s", len(failed), len(results), failed[:20])
