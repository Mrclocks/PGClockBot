"""«گزارش مصرف» of a usage-billed representative: its own page in «اشتراک من», and the owner's page in «مالی»."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.reseller_subscription_pages import shop_owner_context
from app.db.models import BotUser, ResellerProfile
from app.services.authz import is_explicit_owner_staff
from app.services.billing import is_payg
from app.services.db_safe import rollback_quiet
from app.services.finance_desks import visible_finance_tabs
from app.services.formatting import customer_name
from app.services.pasarguard import get_pg
from app.services.payg_forgive import forgive_usage
from app.services.payg_usage_cap import SUGGESTED_GB, clear_cap, set_cap
from app.services.payg_usage_report import usage_report
from app.services.redact import user_safe_error

MINE = "/my-subscription/usage"
OWNER = "/finance/payg"
OWNER_ONLY = "این کار فقط برای مالک اصلی است"
_ID_MAX = 2**31 - 1


def _to(page: str, *, ok: str = "", err: str = "") -> RedirectResponse:
    return RedirectResponse(f"{page}?{urlencode({'err': err} if err else {'ok': ok})}", status_code=303)


def _notes(request: Request) -> dict[str, Any]:
    return {"flash_ok": request.query_params.get("ok"), "flash_err": request.query_params.get("err")}


async def _payg_profile(session: AsyncSession, shop_id: int) -> ResellerProfile | None:
    if not 0 < shop_id <= _ID_MAX:
        return None
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == shop_id))
    return profile if profile is not None and is_payg(profile) else None


def register_payg_usage_pages(
    app: FastAPI, *, render: Callable, require_admin: Callable, require_staff: Callable, get_db: Callable
) -> None:
    @app.get(MINE, response_class=HTMLResponse)
    async def my_usage(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db),
    ) -> Any:
        _owner, profile = await shop_owner_context(session, staff)
        if not is_payg(profile):
            return RedirectResponse("/my-subscription", status_code=303)
        return render(request, "payg_usage.html", {
            "staff": staff, "report": await usage_report(session, profile, get_pg()), "shop_name": "", "cap_choices": SUGGESTED_GB, **_notes(request),
            "page": MINE, "back": "/my-subscription/charges", "back_label": "هزینه‌ها",
        })

    @app.post(f"{MINE}/cap")
    async def save_cap(
        gb: str = Form(""), staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        _owner, profile = await shop_owner_context(session, staff)
        try:
            await set_cap(session, profile, gb)
        except ValueError as exc:
            await rollback_quiet(session)
            return _to(MINE, err=user_safe_error(exc))
        return _to(MINE, ok="سقف مصرف ذخیره شد و از همین حالا شمرده می‌شود")

    @app.post(f"{MINE}/cap/off")
    async def remove_cap(staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db)) -> RedirectResponse:
        _owner, profile = await shop_owner_context(session, staff)
        await clear_cap(session, profile)
        return _to(MINE, ok="سقف مصرف برداشته شد")

    @app.post(f"{OWNER}/{{shop_id}}/cap/off")
    async def remove_cap_of(
        shop_id: int, staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        profile = await _payg_profile(session, shop_id)
        if profile is None:
            return RedirectResponse(OWNER, status_code=303)
        await clear_cap(session, profile, by_owner=True)
        return _to(f"{OWNER}/{shop_id}", ok="سقف مصرف برداشته شد")

    @app.post(f"{OWNER}/{{shop_id}}/forgive")
    async def forgive(
        shop_id: int, start: int = Form(...), end: int = Form(...), staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        page = f"{OWNER}/{shop_id}"
        if not is_explicit_owner_staff(staff):
            return _to(page, err=OWNER_ONLY)
        profile = await _payg_profile(session, shop_id)
        if profile is None:
            return RedirectResponse(OWNER, status_code=303)
        try:
            owed = await forgive_usage(
                session, profile, get_pg(), start=start, end=end, actor=str(staff.get("username") or "owner")
            )
        except ValueError as exc:
            await rollback_quiet(session)
            return _to(page, err=user_safe_error(exc))
        return _to(page, ok=f"بخشیده شد: {owed.text}")

    @app.get(f"{OWNER}/{{shop_id}}", response_class=HTMLResponse)
    async def shop_usage(
        shop_id: int, request: Request, staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db),
    ) -> Any:
        profile = await _payg_profile(session, shop_id)
        if profile is None:
            return RedirectResponse(OWNER, status_code=303)
        person = await session.get(BotUser, shop_id)
        access = await visible_finance_tabs(session, staff)
        return render(request, "payg_usage.html", {
            "staff": staff, "report": await usage_report(session, profile, get_pg()), "finance_access": access,
            "can_forgive": is_explicit_owner_staff(staff), **_notes(request),
            "shop_name": customer_name(person) if person is not None else "", "page": f"{OWNER}/{shop_id}",
            "back": OWNER, "back_label": "نمایندگان مصرفی",
        })
