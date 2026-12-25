"""The owner's «تنظیمات نمایندگی» page: the request button of the bot and the addresses a representative is sent."""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import normalize_pg_base_url
from app.services.platform_identity import is_explicit_owner_staff
from app.services.representative_settings import RepresentativeUrls, representative_urls, save_representative_urls
from app.services.representative_unification import RepresentativeUnifyError, assert_staff_can_manage_representatives

SETTINGS_PATH = "/resellers/settings"
SWITCH_ON = {"1", "on", "true", "yes"}


def register_reseller_settings_pages(app: FastAPI, *, render: Callable, require_admin: Callable, get_db: Callable) -> None:
    async def require_manager(staff: dict = Depends(require_admin)) -> dict:
        try:
            assert_staff_can_manage_representatives(staff)
        except RepresentativeUnifyError:
            raise HTTPException(status_code=403, detail="forbidden") from None
        return staff

    @app.get(SETTINGS_PATH, response_class=HTMLResponse)
    async def reseller_settings_page(
        request: Request, staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db),
    ) -> Response:
        if not is_explicit_owner_staff(staff):
            raise HTTPException(status_code=403, detail="forbidden")
        urls: RepresentativeUrls = await representative_urls(session)
        return render(request, "reseller_settings.html", {
            "staff": staff, "urls": urls,
            "flash_ok": request.query_params.get("ok"), "flash_err": request.query_params.get("err"),
        })

    @app.post("/resellers/panel-url")
    async def reseller_settings_save(
        request: Request, _staff: dict = Depends(require_manager), session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        form = await request.form()
        await save_representative_urls(
            session,
            panel=str(form.get("reseller_panel_base_url") or "").strip().rstrip("/"),
            pg_panel=normalize_pg_base_url(str(form.get("reseller_pg_panel_base_url") or "")),
            show_apply=str(form.get("show_reseller_apply") or "") in SWITCH_ON,
        )
        return RedirectResponse(f"{SETTINGS_PATH}?ok={quote('تنظیمات نمایندگی ذخیره شد')}", status_code=303)
