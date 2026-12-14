"""The owner's «پروکسی خروجی» page (``/settings/proxy``): how Telegram, the panel and payments connect, and the
form that sets a proxy per route. Saving writes ``.env`` and restarts the panel, since every client reads the
addresses when it is built."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.runtime import BOOT_ID
from app.services.maintenance import request_panel_restart
from app.services.outbound_proxy import ProxyRoute, ProxyUrlError
from app.services.outbound_proxy_settings import RouteChoice, save_route_choices
from app.services.outbound_proxy_view import route_forms

logger = logging.getLogger(__name__)

PROXY_PAGE_PATH = "/settings/proxy"
BOOT_ID_MAX = 64
ADDRESS_FIELD_MAX = 600
SAVED_NOT_RESTARTED = "ذخیره شد، ولی پنل دوباره راه‌اندازی نشد؛ برای اعمال، از «نگهداری سرور» پنل را راه‌اندازی مجدد کنید"


def _back(*, ok: str = "", err: str = "") -> RedirectResponse:
    query = f"ok={quote(ok)}" if ok else f"err={quote(err)}"
    return RedirectResponse(f"{PROXY_PAGE_PATH}?{query}", status_code=303)


def _choices_from_form(form: dict[str, str]) -> dict[ProxyRoute, RouteChoice]:
    return {
        route: RouteChoice(
            enabled=form.get(f"{route.value}_enabled") == "1",
            address=str(form.get(f"{route.value}_address") or "")[:ADDRESS_FIELD_MAX],
        )
        for route in ProxyRoute
    }


def register_proxy_pages(app: FastAPI, *, render: Callable, require_admin: Callable) -> None:
    @app.get(PROXY_PAGE_PATH, response_class=HTMLResponse)
    async def proxy_page(request: Request, staff: dict = Depends(require_admin)) -> HTMLResponse:
        return render(request, "settings_proxy.html", {
            "staff": staff,
            "routes": route_forms(),
            "restarting_from": (request.query_params.get("restarting") or "")[:BOOT_ID_MAX],
            "flash_ok": request.query_params.get("ok"),
            "flash_err": request.query_params.get("err"),
        })

    @app.post(PROXY_PAGE_PATH)
    async def proxy_save(request: Request, staff: dict = Depends(require_admin)) -> RedirectResponse:
        form = {key: str(value) for key, value in (await request.form()).items() if isinstance(value, str)}
        try:
            await asyncio.to_thread(save_route_choices, _choices_from_form(form))
        except ProxyUrlError as exc:
            return _back(err=str(exc))
        try:
            await request_panel_restart()
        except ValueError:
            logger.warning("Proxy settings saved but the panel restart was not scheduled", exc_info=True)
            return _back(err=SAVED_NOT_RESTARTED)
        return RedirectResponse(f"{PROXY_PAGE_PATH}?restarting={BOOT_ID}", status_code=303)
