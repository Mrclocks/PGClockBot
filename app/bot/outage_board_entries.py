"""Entry of the outage board in Telegram, shared by the owner's «🎧 پشتیبانی» and its handler."""

from __future__ import annotations

import logging

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.hub_entries import HubEntry
from app.services.db_safe import rollback_quiet
from app.services.outage_reports import count_open_incidents

logger = logging.getLogger(__name__)

OUTAGE_BOARD_CALLBACK = "ogb:l"
ADMIN_OUTAGE_BOARD = HubEntry("btn_adm_outage_reports", OUTAGE_BOARD_CALLBACK, "🚨 گزارش قطعی")
OPEN_OUTAGES_LINE = "🚨 گزارش قطعی باز: {count}"


async def platform_open_outages(session: AsyncSession) -> int:
    """Open platform incidents for the hub badge; the hub still opens if the count fails."""
    try:
        return await count_open_incidents(session, None)
    except SQLAlchemyError:
        await rollback_quiet(session)
        logger.warning("admin ops outage count failed", exc_info=True)
        return 0
