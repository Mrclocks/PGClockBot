"""The owner's «تنظیمات نمایندگی»: a list of sections, each a page of its own at the same address."""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.keyboards import DEFAULT_MENU_ORDER, sync_show_flags_for_order
from app.services.miniapp_shop import PLATFORM_SWITCH, set_platform_shop_miniapps
from app.services.representative_settings import (
    SECTIONS,
    SETTINGS_PATH,
    representative_urls,
    save_apply_switch,
    save_representative_urls,
    settings_section,
)
from app.services.reseller_bots import schedule_shop_menu_sync
from app.services.users import SETTING_GROUPS, TAB_SETTING_GROUPS, get_all_settings

SWITCH_ON = {"1", "on", "true", "yes"}
SAVED = "ذخیره شد."


def _back(section: str) -> RedirectResponse:
    return RedirectResponse(f"{SETTINGS_PATH}?section={section}&ok={quote(SAVED)}", status_code=303)


def register_reseller_settings_pages(app: FastAPI, *, render: Callable, require_admin: Callable, get_db: Callable) -> None:
    # ``require_admin`` lets in the platform's Owner alone.
    @app.get(SETTINGS_PATH, response_class=HTMLResponse)
    async def reseller_settings_page(
        request: Request, staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db),
    ) -> Response:
        params = request.query_params
        section = settings_section(params.get("section") or "")
        names = TAB_SETTING_GROUPS[section.tab] if section and section.tab else []
        return render(request, "reseller_settings.html", {
            "staff": staff, "sections": SECTIONS, "section": section,
            "urls": await representative_urls(session) if section else None,
            "values": await get_all_settings(session) if section else {},
            "tab_groups": names, "groups": {name: SETTING_GROUPS[name] for name in names},
            "settings_form_action": f"/settings?tab={section.tab}&next={quote(section.href, safe='')}" if section else "",
            "shops_switch": PLATFORM_SWITCH,
            "flash_ok": params.get("ok") or (SAVED if params.get("saved") == "1" else None), "flash_err": params.get("err"),
        })

    @app.post("/resellers/settings/apply")
    async def reseller_apply_save(
        request: Request, _staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        form = await request.form()
        await save_apply_switch(
            session, shown=str(form.get("show_reseller_apply") or "") in SWITCH_ON,
            catalog=DEFAULT_MENU_ORDER, show_flags=sync_show_flags_for_order,
        )
        return _back("request")

    @app.post("/resellers/settings/miniapps")
    async def reseller_miniapps_save(
        request: Request, _staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        form = await request.form()
        if await set_platform_shop_miniapps(session, enabled=str(form.get(PLATFORM_SWITCH) or "") in SWITCH_ON):
            # Shop bots' «Open» buttons appear or go away with the switch.
            schedule_shop_menu_sync()
        return _back("shops")

    @app.post("/resellers/panel-url")
    async def reseller_settings_save(
        request: Request, _staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        form = await request.form()
        try:
            await save_representative_urls(
                session,
                panel=str(form.get("reseller_panel_base_url") or ""),
                pg_panel=str(form.get("reseller_pg_panel_base_url") or ""),
            )
        except ValueError as exc:
            return RedirectResponse(f"{SETTINGS_PATH}?section=shops&err={quote(str(exc))}", status_code=303)
        return _back("shops")
