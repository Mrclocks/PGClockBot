"""Orchestration: close receipts whose order can no longer be paid, then update their staff notices."""

from __future__ import annotations

import logging

from aiogram import Bot

from app.db.session import SessionLocal
from app.services.payment_review_messages import sync_review_messages
from app.services.stale_receipts import close_stale_receipts

logger = logging.getLogger(__name__)

SWEEP_MINUTES = 10


async def run_stale_receipt_sweep(bot: Bot) -> None:
    """APScheduler entry: one batch; the rows are committed before any Telegram edit, never raise."""
    try:
        async with SessionLocal() as session:
            closed = await close_stale_receipts(session)
    except Exception:
        logger.exception("stale receipt sweep failed")
        return
    for payment_id in closed:
        try:
            async with SessionLocal() as session:
                await sync_review_messages(session, payment_id, bot=bot)
        except Exception:
            # The receipt is already closed; a notice copy that cannot be edited keeps its old text.
            logger.warning("stale receipt notice sync failed payment=%s", payment_id, exc_info=True)
