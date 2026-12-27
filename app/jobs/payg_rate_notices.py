"""Scheduler job: representatives hear about a changed PAYG price."""

from __future__ import annotations

import logging

from app.db.session import SessionLocal
from app.services.payg_rate_notices import run_rate_notices

logger = logging.getLogger(__name__)


async def run_payg_rate_notices() -> None:
    """One pass; a failed pass is logged and the next one finds the same changes again."""
    try:
        async with SessionLocal() as session:
            sent = await run_rate_notices(session)
    except Exception:  # noqa: BLE001 - background job of last resort; the changes stay recorded as not told
        logger.exception("announcing changed prices failed")
        return
    if sent:
        logger.info("price change notices sent: %s", sent)
