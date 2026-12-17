"""Web panel: turn one customer service off with a reason, back on, and the list of held services."""

from __future__ import annotations

import logging
from collections.abc import Callable
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.db_safe import rollback_quiet
from app.services.service_hold_access import may_hold_services
from app.services.service_holds import LIST_LIMIT, hold_service, list_held_services, release_service

logger = logging.getLogger(__name__)

HOLD_PATH = "/users/{user_id}/services/{service_id}/hold"
LIST_PATH = "/services/held"
FAILED = "تغییر وضعیت سرویس انجام نشد؛ دوباره تلاش کنید"
DONE = {
    "disable": "سرویس غیرفعال شد؛ زمان باقی‌مانده‌اش حفظ شد و به مشتری خبر داده شد",
    "enable": "سرویس در حال فعال شدن دوباره است",
}
ID_MAX = 2**31 - 1


def _back(user_id: int, *, ok: str | None = None, err: str | None = None) -> RedirectResponse:
    key, text = ("err", err) if err else ("ok", ok or "")
    return RedirectResponse(f"/users/{int(user_id)}/edit?{key}={quote(text)}", status_code=303)


def _before(raw: str) -> int | None:
    return int(raw) if raw.isdigit() and 0 < int(raw) <= ID_MAX else None


def register_service_hold_pages(app: FastAPI, *, render: Callable, require_staff: Callable, get_db: Callable) -> None:
    @app.post(HOLD_PATH)
    async def service_hold_action(
        user_id: int, service_id: int, request: Request, staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        form = await request.form()
        action = str(form.get("action") or "")
        if action not in DONE or not 0 < service_id <= ID_MAX:
            return _back(user_id, err="عملیات نامعتبر")
        try:
            if action == "disable":
                await hold_service(session, staff, service_id, form.get("reason"))
            else:
                await release_service(session, staff, service_id)
        except (PermissionError, ValueError) as exc:
            await rollback_quiet(session)
            return _back(user_id, err=str(exc))
        except Exception:
            logger.exception("service hold %s failed service=%s", action, service_id)
            await rollback_quiet(session)
            return _back(user_id, err=FAILED)
        return _back(user_id, ok=DONE[action])

    @app.get(LIST_PATH, response_class=HTMLResponse)
    async def held_services_page(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db),
    ):
        if not may_hold_services(staff):
            return RedirectResponse("/home", status_code=303)
        before = _before(request.query_params.get("before", ""))
        lines, more = await list_held_services(session, staff, before_id=before, limit=LIST_LIMIT)
        return render(request, "held_services.html", {
            "staff": staff, "lines": lines,
            "next_before": lines[-1].hold_id if more and lines else None,
        })
