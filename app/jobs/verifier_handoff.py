"""Orchestration: tell staff about delegated receipts whose verifier call never finished."""

from __future__ import annotations

import logging

from aiogram import Bot

from app.db.session import SessionLocal
from app.services.reseller_bots import open_notify_bot_for_reseller
from app.services.verifier_handoff import hand_over_unfinished

logger = logging.getLogger(__name__)

HANDOFF_CHECK_MINUTES = 1


async def run_verifier_handoff(bot: Bot) -> None:
    """APScheduler entry: one batch; never raises."""
    async with SessionLocal() as session:

        async def open_bot(shop_id: int | None) -> tuple[Bot | None, bool]:
            if shop_id is None:
                return bot, False
            return await open_notify_bot_for_reseller(session, shop_id)

        try:
            handed = await hand_over_unfinished(session, open_bot=open_bot)
        except Exception:
            logger.exception("verifier handoff sweep failed")
            return
    if handed:
        logger.info("verifier handoff receipts=%s", handed)
