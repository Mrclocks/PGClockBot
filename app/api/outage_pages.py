"""«گزارش قطعی» tab of the «پشتیبانی» area: open incidents, recently closed ones, settings.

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
from app.services.shop_scope import is_platform_admin, shop_owner_id
from app.services.support_nav import OUTAGE_PAGE, OUTAGE_PERMISSION, support_tabs
from app.services.users import set_settings_bulk

logger = logging.getLogger(__name__)

SETTINGS_PERMISSION = "shop_settings"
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
    """The shop a staff member works in; ``None`` is the platform."""

    reseller_id: int | None


def outage_scope(staff: dict) -> OutageScope | None:
    if is_platform_admin(staff):
        return OutageScope(None)
    shop = shop_owner_id(staff)
    return OutageScope(shop) if shop else None


def can_edit_settings(staff: dict) -> bool:
    return is_platform_admin(staff) or can_shop(authz_from_staff(staff), SETTINGS_PERMISSION)


def parse_incident_id(raw: object) -> int | None:
    text = str(raw or "")
    return int(text) if text.isdigit() and len(text) <= 9 else None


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
        context = {
            "staff": staff,
            "board": board,
            "policy": board.policy,
            "operator_choices": OPERATORS,
            "province_choices": PROVINCES,
            "bounds": OUTAGE_BOUNDS,
            "can_edit_settings": can_edit_settings(staff),
            "is_platform": scope.reseller_id is None,
            "open_settings": can_edit_settings(staff) and (reopen_settings or request.query_params.get("settings") == "1"),
            "support_tabs": support_tabs(staff),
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
        return RedirectResponse(f"{OUTAGE_PAGE}?settings=1&ok=saved", status_code=303)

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
