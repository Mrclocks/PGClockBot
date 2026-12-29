"""Scheduler job: approve moved representatives the owner agreed to, and connect the bots they had."""

from __future__ import annotations

import logging

from app.db.session import SessionLocal
from app.services.bot_migration.shop_connect import approve_moved_representatives, connect_moved_bot

logger = logging.getLogger(__name__)


async def run_shop_connect_job() -> None:
    """One small pass; a failed pass is logged and what is left waits for the next run."""
    for step in (approve_moved_representatives, connect_moved_bot):
        try:
            await step(SessionLocal)
        except Exception:  # noqa: BLE001 - background job of last resort; the waiting lists stay saved
            logger.exception("moved representative step %s failed", step.__name__)
