"""Shared small parts of the PasarGuard page modules: redirects back with a message and modal fragments."""

from __future__ import annotations

import html
from urllib.parse import quote

from fastapi.responses import HTMLResponse, RedirectResponse

from app.services.pg_action_errors import PANEL_FAILURES, PANEL_SILENT, panel_error_text

__all__ = ["PANEL_FAILURES", "PANEL_SILENT", "back_to", "fragment_error", "panel_error_text"]


def back_to(path: str, *, ok: str | None = None, err: str | None = None) -> RedirectResponse:
    """Return to a list page with one message."""
    key, message = ("err", err) if err is not None else ("ok", ok or "")
    joiner = "&" if "?" in path else "?"
    return RedirectResponse(f"{path}{joiner}{key}={quote(message, safe='')}", status_code=303)


def fragment_error(message: str, *, status_code: int = 403) -> HTMLResponse:
    """A modal body that only says why the form cannot be shown."""
    return HTMLResponse(f'<div class="flash err">{html.escape(message)}</div>', status_code=status_code)
