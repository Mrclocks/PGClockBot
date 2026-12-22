"""What a PasarGuard page or bot action may end with, and the safe words staff read about it."""

from __future__ import annotations

import logging

import httpx

from app.services.pasarguard import PasarGuardError
from app.services.pg_quota import PgQuotaError
from app.services.provision_gate import ProvisionError
from app.services.redact import user_safe_error

logger = logging.getLogger(__name__)

PANEL_UNREACHABLE = "خطا در ارتباط با پاسارگارد"
PANEL_SILENT = "پاسارگارد به‌موقع پاسخ نداد؛ اگر چیزی را تغییر می‌دادید، پیش از تکرار ببینید انجام شده است یا نه"
NOTHING_CHANGED = "چیزی تغییر نکرده بود"
# A refused value, a panel refusal, a quota or billing limit, or a panel that does not answer.
PANEL_FAILURES = (ValueError, PasarGuardError, PgQuotaError, ProvisionError, httpx.HTTPError)


def panel_error_text(exc: Exception) -> str:
    """What staff read about a failed request; the detail stays in the server log."""
    if isinstance(exc, PasarGuardError):
        return exc.user_message(fallback=PANEL_UNREACHABLE)
    if isinstance(exc, httpx.HTTPError):
        logger.warning("PasarGuard did not answer an action", exc_info=exc)
        return PANEL_SILENT
    if isinstance(exc, (PgQuotaError, ProvisionError)):
        return exc.message
    if isinstance(exc, ValueError):
        return str(exc)
    logger.warning("PasarGuard action failed", exc_info=exc)
    return user_safe_error(exc, fallback=PANEL_UNREACHABLE)
