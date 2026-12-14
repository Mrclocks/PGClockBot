"""Staff alerts for outage incidents that reached their shop's threshold.

An incident marked ``pending`` is claimed (``pending`` -> ``sending``, committed) before any
Telegram call, so two workers never send it. A worker that dies mid-send leaves ``sending``; the
next run moves it to ``review`` and never sends it again, because a recipient may already have it.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import OutageIncident
from app.services.outage_reports import ALERT_PENDING, incident_alert_card, incident_stats_many, scope_policy
from app.services.staff_notice_card import NoticeCard

logger = logging.getLogger(__name__)

NOTIFY_KEY = "notify_outage_report"
ALERT_SENDING = "sending"
ALERT_SENT = "sent"
ALERT_REVIEW = "review"
ALERT_SKIPPED = "skipped"
ALERT_BATCH = 20
STALE_SENDING_AFTER = timedelta(minutes=5)
RETRY_AFTER = timedelta(minutes=1)
WEB_PAGE = "/outage-reports"
AlertOutcome = Literal["sent", "skipped", "pending", "review"]
_SETTLED: dict[str, str] = {"sent": ALERT_SENT, "skipped": ALERT_SKIPPED, "pending": ALERT_PENDING, "review": ALERT_REVIEW}


@dataclass(frozen=True, slots=True)
class OutageAlert:
    incident_id: int
    shop_id: int | None
    card: NoticeCard

    @property
    def text(self) -> str:
        return self.card.text()


def alert_markup(incident_id: int, *, resolved: bool = False) -> InlineKeyboardMarkup:
    """Refresh and resolve act on the alert itself; the web page when the panel has public HTTPS."""
    rows = [[InlineKeyboardButton(text="🔄 آمار تازه", callback_data=f"oga:r:{int(incident_id)}")]]
    if not resolved:
        rows[0].append(InlineKeyboardButton(text="✅ رفع شد", callback_data=f"oga:x:{int(incident_id)}"))
    base_url = get_settings().public_base_url.rstrip("/")
    if base_url.startswith("https://"):
        rows.append([InlineKeyboardButton(text="🌐 گزارش‌ها در پنل وب", url=base_url + WEB_PAGE)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _alert(session: AsyncSession, incident: OutageIncident) -> OutageAlert:
    stats = (await incident_stats_many(session, [incident.id]))[incident.id]
    window = (await scope_policy(session, incident.reseller_id)).window_minutes
    return OutageAlert(incident.id, incident.reseller_id, incident_alert_card(incident, stats, window_minutes=window))


async def process_outage_alerts(
    session: AsyncSession, send: Callable[[OutageAlert], Awaitable[AlertOutcome]]
) -> None:
    """Send the due alerts of one batch; one failing alert does not stop the others."""
    now = datetime.now(timezone.utc)
    await session.execute(
        update(OutageIncident)
        .where(OutageIncident.alert_status == ALERT_SENDING, OutageIncident.alert_attempted_at < now - STALE_SENDING_AFTER)
        .values(alert_status=ALERT_REVIEW)
    )
    due = list(await session.scalars(
        select(OutageIncident)
        .where(OutageIncident.alert_status == ALERT_PENDING)
        .where((OutageIncident.alert_attempted_at.is_(None)) | (OutageIncident.alert_attempted_at < now - RETRY_AFTER))
        .order_by(OutageIncident.id)
        .limit(ALERT_BATCH)
    ))
    alerts = [await _alert(session, incident) for incident in due]
    await session.commit()
    for alert in alerts:
        try:
            await _deliver(session, alert, send)
        except Exception:  # noqa: BLE001 - per item: log, settle what is known and move on
            await session.rollback()
            logger.exception("outage alert failed incident=%s", alert.incident_id)


async def _deliver(
    session: AsyncSession, alert: OutageAlert, send: Callable[[OutageAlert], Awaitable[AlertOutcome]]
) -> None:
    claim = await session.execute(
        update(OutageIncident)
        .where(OutageIncident.id == alert.incident_id, OutageIncident.alert_status == ALERT_PENDING)
        .values(alert_status=ALERT_SENDING, alert_attempted_at=datetime.now(timezone.utc))
    )
    await session.commit()
    if claim.rowcount != 1:
        return
    outcome = await send(alert)
    await session.execute(
        update(OutageIncident)
        .where(OutageIncident.id == alert.incident_id, OutageIncident.alert_status == ALERT_SENDING)
        .values(alert_status=_SETTLED.get(outcome, ALERT_REVIEW))
    )
    await session.commit()
