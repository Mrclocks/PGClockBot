"""Remember the names of the panel's groups and templates, so a backup can tell which plan used which."""

from __future__ import annotations

import logging

from app.db.session import SessionLocal
from app.services.panel_match import PanelUnreadable
from app.services.pasarguard import get_pg
from app.services.plan_links import remember_names

logger = logging.getLogger(__name__)

NAMES_REFRESH_MINUTES = 60


async def run_panel_link_names() -> None:
    """Scheduler entry; the names seen last stay while the panel does not answer."""
    async with SessionLocal() as session:
        try:
            await remember_names(session, get_pg())
        except PanelUnreadable:
            logger.warning("panel group names were not refreshed", exc_info=True)
        except Exception:
            await session.rollback()
            logger.exception("remembering panel group names failed")
