"""Scheduler job: outage alerts to staff, then closing quiet incidents and purging old reports."""

from __future__ import annotations

import asyncio
import logging
from functools import partial

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter

from app.config import get_settings
from app.db.session import SessionLocal
from app.services.notifications import _shop_recipient_chat_ids, notify_enabled
from app.services.outage_alerts import NOTIFY_KEY, AlertOutcome, OutageAlert, alert_markup, process_outage_alerts
from app.services.outage_reports import expire_quiet_incidents, purge_old_reports
from app.services.reseller_bots import open_notify_bot_for_reseller
from app.services.staff_notice_card import send_notice_card

logger = logging.getLogger(__name__)

SEND_TIMEOUT_SECONDS = 20
PER_CHAT_PAUSE_SECONDS = 1


async def _send_alert(bot: Bot, alert: OutageAlert) -> AlertOutcome:
    send_bot, should_close = bot, False
    async with SessionLocal() as session:
        if not await notify_enabled(session, NOTIFY_KEY, reseller_id=alert.shop_id):
            return "skipped"
        if alert.shop_id is None:
            targets = list(dict.fromkeys(get_settings().admin_ids))
        else:
            targets = await _shop_recipient_chat_ids(session, alert.shop_id, NOTIFY_KEY)
            send_bot, should_close = await open_notify_bot_for_reseller(session, alert.shop_id)
        await session.commit()
    if send_bot is None or not targets:
        return "skipped"
    try:
        return await _send_to_targets(send_bot, alert, targets)
    finally:
        if should_close:
            await send_bot.session.close()


async def _send_to_targets(bot: Bot, alert: OutageAlert, targets: list[int]) -> AlertOutcome:
    markup = alert_markup(alert.incident_id)
    outcome: AlertOutcome = "sent"
    for chat_id in targets:
        try:
            await asyncio.wait_for(
                send_notice_card(bot, chat_id, alert.card, markup=markup),
                timeout=SEND_TIMEOUT_SECONDS,
            )
        except (TelegramRetryAfter, TelegramAPIError, OSError, asyncio.TimeoutError):
            # Others may already have it; the alert is not sent again.
            logger.warning("outage alert delivery needs review incident=%s chat=%s", alert.incident_id, chat_id, exc_info=True)
            outcome = "review"
        await asyncio.sleep(PER_CHAT_PAUSE_SECONDS)
    return outcome


async def run_outage_alerts(bot: Bot) -> None:
    for step, run in (
        ("alerts", lambda session: process_outage_alerts(session, partial(_send_alert, bot))),
        ("expire", expire_quiet_incidents),
        ("purge", purge_old_reports),
    ):
        try:
            async with SessionLocal() as session:
                await run(session)
        except Exception:  # noqa: BLE001 - one failing step must not stop the others or the scheduler
            logger.exception("outage job step failed step=%s", step)
