"""Orchestration: retry or refund paid orders whose delivery failed (see paid_order_recovery)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy.exc import SQLAlchemyError

from app.bot import create_bot
from app.db.session import SessionLocal
from app.services.paid_order_recovery import due_failure_ids, notify_recovery_result, recover_one
from app.services.pg_link_watchdog import panel_answers
from app.services.stranded_orders import list_stranded_orders

logger = logging.getLogger(__name__)


async def _list_stranded_orders() -> None:
    try:
        async with SessionLocal() as session:
            added = await list_stranded_orders(session, now=datetime.now(timezone.utc))
    except SQLAlchemyError:
        # The retries below do not depend on it; the next run lists what this one missed.
        logger.warning("listing stranded paid orders failed", exc_info=True)
        return
    if added:
        logger.warning("listed %s paid orders that had no delivery and no failure record", added)


async def run_paid_order_recovery() -> None:
    """APScheduler entry: one batch; each order in its own session, never raise out of the job."""
    try:
        await _list_stranded_orders()
        async with SessionLocal() as session:
            failure_ids = await due_failure_ids(session, now=datetime.now(timezone.utc))
        if not failure_ids:
            return
        panel_up = await panel_answers()
        bot = None
        try:
            for failure_id in failure_ids:
                async with SessionLocal() as session:
                    try:
                        result = await recover_one(
                            session, failure_id, now=datetime.now(timezone.utc), panel_up=panel_up
                        )
                        if result is None:
                            continue
                        bot = bot or create_bot()
                        await notify_recovery_result(session, bot, result)
                    except Exception:
                        # One bad row must not stop the batch; its lease expires and it is retried.
                        logger.exception("paid order recovery failed failure=%s", failure_id)
        finally:
            if bot is not None:
                await bot.session.close()
    except Exception:
        logger.exception("paid order recovery job failed")
