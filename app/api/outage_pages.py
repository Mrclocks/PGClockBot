"""«گزارش قطعی» page in the «مشتری و سرویس» settings area: open incidents, recently closed ones, settings.

The scope comes from the signed-in staff only: the platform owner sees every shop's reports on the
platform's incidents, a shop's staff with ``outage_reports`` see their own shop's. Changing the
settings also needs ``shop_settings`` (the owner always has it). No form field names a shop.
Rules live in ``app.services.outage_reports`` and ``app.services.outage_settings``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import quote

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.authz import authz_from_staff, can_shop
from app.services.outage_catalog import OPERATORS, PROVINCES
from app.services.outage_reports import OutageError, incident_board, resolve_incident
from app.services.outage_settings import OUTAGE_BOUNDS, OutageForm, OutageSettingsError, settings_from_form
from app.services.resellers import RESELLER_SETTINGS_TABS
from app.services.settings_tab_groups import (
    CUSTOMER_AREA,
    OUTAGE_PAGE,
    OUTAGE_PERMISSION,
    OUTAGE_TAB_KEY,
    group_settings_tabs,
    settings_area,
    tabs_with_page_tabs,
)
from app.services.shop_scope import is_platform_admin, shop_owner_id
from app.services.users import SETTINGS_TABS, set_settings_bulk

logger = logging.getLogger(__name__)

SETTINGS_PERMISSION = "shop_settings"
SETTINGS_MODAL = "modal-outage-settings"
NO_SHOP = "محدوده فروشگاه مشخص نیست — به این بخش دسترسی ندارید"
NO_SETTINGS_ACCESS = "برای تغییر تنظیمات گزارش قطعی به «تنظیمات ربات فروشگاه» هم نیاز دارید."
# Fixed result messages; the address carries only the code, never text to show.
RESULTS = {
    "saved": "تنظیمات گزارش قطعی ذخیره شد.",
    "resolved": "رفع قطعی ثبت شد.",
    "resolved_notified": "رفع قطعی ثبت شد و به گزارش‌دهندگان خبر داده می‌شود.",
}


@dataclass(frozen=True, slots=True)
class OutageScope:
    """The shop a staff member works in (``None`` = platform) and where its settings live."""

    reseller_id: int | None
    settings_base: str


def outage_scope(staff: dict) -> OutageScope | None:
    if is_platform_admin(staff):
        return OutageScope(None, "/settings")
    shop = shop_owner_id(staff)
    return OutageScope(shop, "/shop-settings") if shop else None


def can_edit_settings(staff: dict) -> bool:
    return is_platform_admin(staff) or can_shop(authz_from_staff(staff), SETTINGS_PERMISSION)


def parse_incident_id(raw: object) -> int | None:
    text = str(raw or "")
    return int(text) if text.isdigit() and len(text) <= 10 else None


async def submitted_settings(request: Request) -> OutageForm:
    form = await request.form()
    return OutageForm(
        values={key: form.get(key) for key in form.keys() if key not in {"operators", "provinces"}},
        operators=tuple(str(v) for v in form.getlist("operators")),
        provinces=tuple(str(v) for v in form.getlist("provinces")),
    )


def _deny() -> RedirectResponse:
    return RedirectResponse("/dashboard?err=" + quote(NO_SHOP), status_code=303)


def _done(code: str) -> RedirectResponse:
    return RedirectResponse(f"{OUTAGE_PAGE}?ok={code}", status_code=303)


def register_outage_pages(
    app: object,
    *,
    render: Callable[..., HTMLResponse],
    require_perm: Callable[[str], Callable[..., object]],
    get_db: Callable[..., object],
) -> None:
    require_outage = require_perm(OUTAGE_PERMISSION)

    async def page(
        request: Request, session: AsyncSession, staff: dict, scope: OutageScope, *,
        error: str | None = None, reopen_settings: bool = False, status_code: int = 200,
    ) -> HTMLResponse:
        board = await incident_board(session, scope.reseller_id)
        tabs = SETTINGS_TABS if scope.reseller_id is None else RESELLER_SETTINGS_TABS
        context = {
            "staff": staff,
            "board": board,
            "policy": board.policy,
            "operator_choices": OPERATORS,
            "province_choices": PROVINCES,
            "bounds": OUTAGE_BOUNDS,
            "can_edit_settings": can_edit_settings(staff),
            "is_platform": scope.reseller_id is None,
            "settings_modal": SETTINGS_MODAL,
            "reopen_settings": reopen_settings,
            "tab_nav": group_settings_tabs(tabs_with_page_tabs(tabs, staff), OUTAGE_TAB_KEY, area=CUSTOMER_AREA),
            "settings_area": settings_area(CUSTOMER_AREA, base=scope.settings_base, bot_title="تنظیمات ربات"),
            "settings_base": scope.settings_base,
            "flash_ok": None if error else RESULTS.get(request.query_params.get("ok") or ""),
            "flash_err": error,
        }
        return render(request, "outage_reports.html", context, status_code=status_code)

    @app.get(OUTAGE_PAGE, response_class=HTMLResponse)
    async def outage_page(request: Request, staff: dict = Depends(require_outage), session: AsyncSession = Depends(get_db)):
        scope = outage_scope(staff)
        if scope is None:
            return _deny()
        return await page(request, session, staff, scope)

    @app.post(OUTAGE_PAGE + "/settings")
    async def outage_settings_save(
        request: Request, staff: dict = Depends(require_outage), session: AsyncSession = Depends(get_db)
    ):
        scope = outage_scope(staff)
        if scope is None:
            return _deny()
        if not can_edit_settings(staff):
            return await page(request, session, staff, scope, error=NO_SETTINGS_ACCESS, status_code=403)
        try:
            values = settings_from_form(await submitted_settings(request))
        except OutageSettingsError as exc:
            return await page(request, session, staff, scope, error=str(exc), reopen_settings=True, status_code=400)
        await set_settings_bulk(session, values, reseller_id=scope.reseller_id or 0)
        return _done("saved")

    @app.post(OUTAGE_PAGE + "/{incident_id}/resolve")
    async def outage_resolve(
        incident_id: str, request: Request,
        staff: dict = Depends(require_outage), session: AsyncSession = Depends(get_db),
    ):
        scope, iid = outage_scope(staff), parse_incident_id(incident_id)
        if scope is None:
            return _deny()
        try:
            if iid is None:
                raise OutageError("درخواست نامعتبر است.")
            result = await resolve_incident(session, iid, scope=scope.reseller_id)
        except OutageError as exc:
            return await page(request, session, staff, scope, error=str(exc), status_code=400)
        return _done("resolved_notified" if result.notified else "resolved")
