"""Scheduler job: finish rewards and reward reversals that failed right after their sale or refund."""

from __future__ import annotations

import logging

from app.db.session import SessionLocal
from app.services.reward_followup_runner import run_due_followups

logger = logging.getLogger(__name__)


async def run_reward_followups() -> None:
    """One pass; a failed pass is logged and retried on the next run."""
    try:
        async with SessionLocal() as session:
            finished = await run_due_followups(session)
        if finished:
            logger.info("reward follow-ups finished %s", finished)
    except Exception:  # noqa: BLE001 - background job of last resort; the rows stay due
        logger.exception("reward follow-up pass failed")
