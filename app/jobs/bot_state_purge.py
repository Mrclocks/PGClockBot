"""Scheduler job: forget conversation steps nobody came back to."""

from __future__ import annotations

import logging

from app.db.session import SessionLocal
from app.services.bot_states import purge_old_steps

logger = logging.getLogger(__name__)


async def run_bot_state_purge() -> None:
    try:
        async with SessionLocal() as session:
            removed = await purge_old_steps(session)
        if removed:
            logger.info("bot steps purged count=%s", removed)
    except Exception:  # noqa: BLE001 - background job of last resort; the next run tries again
        logger.exception("bot step purge failed")
