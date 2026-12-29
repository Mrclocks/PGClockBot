"""Scheduler job: renew the panel's Let's Encrypt certificate before it expires; needs no bot."""

from __future__ import annotations

import asyncio
import logging

from app.services import old_links_domain
from app.services.ssl_renewal import FAILED, REFRESHED, RENEWED, renew_if_due

logger = logging.getLogger(__name__)

CHECK_HOURS = 12


async def run_ssl_renewal() -> None:
    try:
        outcome = await asyncio.to_thread(renew_if_due)
    except Exception:  # noqa: BLE001 - logged; the next run tries again
        logger.exception("certificate renewal check failed")
        return
    if outcome.status in (RENEWED, REFRESHED):
        logger.info("panel certificate %s; expires %s", outcome.status, outcome.expires_at)
    elif outcome.status == FAILED:
        logger.warning("panel certificate renewal failed; expires %s", outcome.expires_at)
    await _renew_old_domain()


async def _renew_old_domain() -> None:
    """The certificate of the bot this install was moved from; also tries again when port 443 was taken."""
    from app.api.old_links_server import old_links_server  # deferred: the scheduler is also imported where no web server runs

    try:
        changed = await asyncio.to_thread(old_links_domain.renew_if_due)
        if changed or old_links_server.error:
            await old_links_server.restart()
    except Exception:  # noqa: BLE001 - logged; the next run tries again
        logger.exception("certificate check of the old bot's domain failed")
