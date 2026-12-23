"""Scheduler job: panel users of representatives moved from another bot go to their new panel admin."""

from __future__ import annotations

import logging

from app.db.session import SessionLocal
from app.services.bot_migration.shop_handover import run_shop_handover
from app.services.pasarguard import get_pg

logger = logging.getLogger(__name__)


async def run_shop_handover_job() -> None:
    """One bounded pass; a failed pass is logged and retried on the next run."""
    try:
        moved = await run_shop_handover(SessionLocal, get_pg())
    except Exception:  # noqa: BLE001 - background job of last resort; the list of users to move stays saved
        logger.exception("representative handover pass failed")
        return
    if moved:
        logger.info("panel users given to moved representatives: %s", moved)
