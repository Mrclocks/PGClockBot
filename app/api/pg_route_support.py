"""Shared small parts of the PasarGuard page modules: redirects back with a message and modal fragments."""

from __future__ import annotations

import html
import logging
from urllib.parse import quote

import httpx
from fastapi.responses import HTMLResponse, RedirectResponse

from app.services.pasarguard import PasarGuardError
from app.services.pg_quota import PgQuotaError
from app.services.redact import user_safe_error

logger = logging.getLogger(__name__)

PANEL_UNREACHABLE = "خطا در ارتباط با پاسارگارد"
PANEL_SILENT = "پاسارگارد به‌موقع پاسخ نداد؛ اگر چیزی را تغییر می‌دادید، پیش از تکرار ببینید انجام شده است یا نه"
# What a page action may end with: a refused value, a panel refusal, a quota, or a panel that does not answer.
PANEL_FAILURES = (ValueError, PasarGuardError, PgQuotaError, httpx.HTTPError)


def back_to(path: str, *, ok: str | None = None, err: str | None = None) -> RedirectResponse:
    """Return to a list page with one message."""
    key, message = ("err", err) if err is not None else ("ok", ok or "")
    joiner = "&" if "?" in path else "?"
    return RedirectResponse(f"{path}{joiner}{key}={quote(message, safe='')}", status_code=303)


def panel_error_text(exc: Exception) -> str:
    """What staff read about a failed request; the detail stays in the server log."""
    if isinstance(exc, PasarGuardError):
        return exc.user_message(fallback=PANEL_UNREACHABLE)
    if isinstance(exc, httpx.HTTPError):
        logger.warning("PasarGuard did not answer a page action", exc_info=exc)
        return PANEL_SILENT
    if isinstance(exc, PgQuotaError):
        return exc.message
    if isinstance(exc, ValueError):
        return str(exc)
    logger.warning("PasarGuard page action failed", exc_info=exc)
    return user_safe_error(exc, fallback=PANEL_UNREACHABLE)


def fragment_error(message: str, *, status_code: int = 403) -> HTMLResponse:
    """A modal body that only says why the form cannot be shown."""
    return HTMLResponse(f'<div class="flash err">{html.escape(message)}</div>', status_code=status_code)
