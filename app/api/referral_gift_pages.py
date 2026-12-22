"""Marketing › «باشگاه مشتریان» › «هدیهٔ دعوت»: invite gift settings and the staff review of gifts."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.gift_plans import gift_plan_choices
from app.services.numbers import to_fa_digits
from app.services.referral_gift_settings import (
    KIND_UNITS,
    MAX_AMOUNT,
    MAX_EXPIRE_DAYS,
    MAX_HOLD_HOURS,
    MAX_MONTHLY_CAP,
    load_settings,
    referral_gift_scope,
    save_settings,
    settings_from_form,
)
from app.services.reward_grant_review import FILTERS, grant_counts, list_grants, resolve_grant
from app.services.reward_grants import SOURCE_LABELS, STATUS_LABELS, grant_amount_label
from app.services.staff_audit import actor_from_staff

PAGE = "/referral-gifts"
FILTER_LABELS: dict[str, str] = {
    "review": "نیاز به بررسی",
    "available": "آمادهٔ استفاده",
    "pending": "در انتظار",
    "applied": "اعمال‌شده",
    "closed": "منقضی یا لغو",
}
FILTER_ICONS: dict[str, str] = {
    "review": "alert", "available": "gift", "pending": "clock", "applied": "check", "closed": "close",
}


def _back(*, ok: str = "", err: str = "", filter_name: str = "") -> RedirectResponse:
    query = f"err={quote(err)}" if err else f"ok={quote(ok)}"
    if filter_name in FILTERS:
        query += f"&filter={filter_name}"
    return RedirectResponse(f"{PAGE}?{query}", status_code=303)


def _filter_cells(counts: dict[str, int], active: str) -> list[dict[str, Any]]:
    return [
        {"label": FILTER_LABELS[name], "value": to_fa_digits(counts.get(name, 0)), "icon": FILTER_ICONS[name],
         "href": f"{PAGE}?filter={name}", "active": name == active}
        for name in FILTERS
    ]


def register_referral_gift_pages(app: FastAPI, *, render: Callable, require_staff: Callable, get_db: Callable) -> None:
    @app.get(PAGE, response_class=HTMLResponse)
    async def referral_gifts_page(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db),
    ) -> Any:
        try:
            shop_id = referral_gift_scope(staff)
        except PermissionError:
            return RedirectResponse("/home", status_code=303)
        requested = str(request.query_params.get("filter") or "")
        active = requested if requested in FILTERS else FILTERS[0]
        counts = await grant_counts(session, shop_id)
        return render(request, "referral_gifts.html", {
            "staff": staff, "settings": await load_settings(session, shop_id),
            "rows": await list_grants(session, shop_id, filter_name=active), "active_filter": active,
            "filter_cells": _filter_cells(counts, active),
            "kind_units": KIND_UNITS, "max_amount": MAX_AMOUNT, "gift_plans": await gift_plan_choices(session, shop_id), "max_hold_hours": MAX_HOLD_HOURS,
            "max_expire_days": MAX_EXPIRE_DAYS, "max_monthly_cap": MAX_MONTHLY_CAP,
            "status_labels": STATUS_LABELS, "source_labels": SOURCE_LABELS, "amount_label": grant_amount_label,
            "flash_ok": request.query_params.get("ok"), "flash_err": request.query_params.get("err"),
        })

    @app.post(f"{PAGE}/settings")
    async def referral_gifts_settings(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        try:
            shop_id = referral_gift_scope(staff)
        except PermissionError:
            return RedirectResponse("/home", status_code=303)
        try:
            await save_settings(session, shop_id, settings_from_form(await request.form()))
        except ValueError as exc:
            return _back(err=str(exc))
        return _back(ok="تنظیمات هدیهٔ دعوت ذخیره شد")

    @app.post(PAGE + "/{grant_id}/resolve")
    async def referral_gift_resolve(
        grant_id: int, request: Request, staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        try:
            shop_id = referral_gift_scope(staff)
        except PermissionError:
            return RedirectResponse("/home", status_code=303)
        form = await request.form()
        filter_name = str(form.get("filter") or "")
        try:
            await resolve_grant(
                session, shop_id, grant_id, outcome=str(form.get("outcome") or ""),
                actor=actor_from_staff(staff, shop_id=shop_id),
            )
        except ValueError as exc:
            return _back(err=str(exc), filter_name=filter_name)
        return _back(ok="تصمیم هدیه ثبت شد", filter_name=filter_name)
