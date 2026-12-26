"""Scheduler job: a representative whose removal was cut off by a restart gets its account back."""

from __future__ import annotations

import logging

from app.db.session import SessionLocal
from app.services.pasarguard import get_pg
from app.services.shop_closing import put_back_abandoned

logger = logging.getLogger(__name__)


async def run_shop_closing_job() -> None:
    """One pass; a failed pass is logged and retried on the next run."""
    try:
        async with SessionLocal() as session:
            found = await put_back_abandoned(session, get_pg())
    except Exception:  # noqa: BLE001 - background job of last resort; the saved accounts stay for the next run
        logger.exception("putting unfinished closings back failed")
        return
    if found:
        logger.info("unfinished closings handled: %s", found)
