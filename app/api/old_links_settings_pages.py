"""«لینک‌های ربات قبلی» in the domains settings: connects the old bot's domain so saved links keep opening."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.old_links_server import HTTPS_PORT, old_links_server
from app.config import get_settings
from app.services import old_links_domain, ssl_certs
from app.services.old_service_links import count_old_links, has_old_links, old_bot_domain
from app.services.service_control import schedule_panel_restart

logger = logging.getLogger(__name__)

PAGE = "/settings?tab=ssl"
BUSY = "یک عملیات SSL در حال اجراست"
CONNECTED = "دامنهٔ ربات قبلی وصل شد"
RESTART_NEEDED = "گواهی گرفته شد؛ برای شروع، سرویس را یک بار ری‌استارت کنید."
UNEXPECTED = "وصل‌کردن دامنه ناموفق بود؛ دوباره امتحان کنید."

_running: set[asyncio.Task[None]] = set()
_last: dict[str, str] = {"error": ""}  # how the last try ended, for a page opened after it


async def old_links_view(session: AsyncSession) -> dict[str, Any] | None:
    """What the section shows; None for an install without such links."""
    count = await count_old_links(session)
    if not count:
        return None
    state = await asyncio.to_thread(old_links_domain.read_domain)
    return {
        "count": count, "connected": state.get("domain") or "",
        "domain": state.get("domain") or await old_bot_domain(session),
        "email": state.get("email") or "", "error": _last["error"] or old_links_server.error or state.get("error") or "",
    }


def _finish(message: str, *, is_ok: bool) -> None:
    ssl_certs._set_progress(pct=100, stage="done" if is_ok else "error", message=message, done=True, ok=is_ok)


async def _open_links() -> str:
    """Start answering the domain just connected; the reason when that did not work."""
    if get_settings().web_port != HTTPS_PORT:
        await old_links_server.restart()
        return old_links_server.error
    if await asyncio.to_thread(old_links_domain.own_certificate) is None:
        return ""  # the panel answers it already
    # A panel that holds port 443 itself takes a second certificate only while it starts.
    is_scheduled = await asyncio.to_thread(schedule_panel_restart, delay_sec=3.5, reason="old links domain")
    return "" if is_scheduled else RESTART_NEEDED


async def _connect(domain: str, email: str) -> None:
    try:
        await asyncio.to_thread(old_links_domain.connect, domain, email)
        error = await _open_links()
    except ValueError as exc:
        error = str(exc)
    except Exception:  # noqa: BLE001 - background step of last resort: the page must learn that it ended
        logger.exception("connecting the old bot's domain failed")
        error = UNEXPECTED
    finally:
        ssl_certs.release_job()
    _last["error"] = error
    await asyncio.to_thread(_finish, error or CONNECTED, is_ok=not error)


def _back(**note: str) -> RedirectResponse:
    return RedirectResponse(PAGE + "".join(f"&{key}={quote(text)}" for key, text in note.items()), status_code=303)


def register_old_links_settings(app: FastAPI, *, get_db: Callable[..., Any], require_admin: Callable[..., Any]) -> None:
    @app.post("/settings/old-links")
    async def connect_old_domain(
        request: Request, _staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db)
    ) -> RedirectResponse:
        if not await has_old_links(session):
            return _back()
        form = await request.form()
        _last["error"] = ""
        if form.get("action") == "disconnect":
            await asyncio.to_thread(old_links_domain.disconnect)
            await old_links_server.restart()
            return _back(ok="دامنهٔ ربات قبلی جدا شد")
        domain = ssl_certs.normalize_domain(str(form.get("old_domain") or ""))
        email = str(form.get("old_email") or "").strip()
        if not ssl_certs.is_valid_domain(domain):
            return _back(err=old_links_domain.BAD_DOMAIN)
        if not ssl_certs.claim_job():
            return _back(err=BUSY)
        ssl_certs._set_progress(pct=3, stage="queued", message="در صف…", done=False)
        task = asyncio.create_task(_connect(domain, email), name="old-links-domain")
        _running.add(task)
        task.add_done_callback(_running.discard)
        return _back(working="1")
