"""«سرویس‌های اضطراری»: the desk's emergency service requests, with approve and reject."""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, UserService
from app.services.authz import authz_from_staff, can_shop
from app.services.emergency_notices import tell_customer
from app.services.service_emergency import (
    STATUS_LABELS,
    EmergencyError,
    approve_emergency,
    list_emergencies,
    reject_emergency,
)
from app.services.shop_scope import is_platform_admin, shop_owner_id
from app.services.users import get_all_settings


PAGE = "/emergency"
PERMISSION = "emergency_service"
STATUS_TONES = {"pending": "pending", "applying": "pending", "review": "pending", "applied": "approved",
                "rejected": "rejected"}


def emergency_scope(staff: dict) -> int | None:
    """The desk the caller manages (``None`` = the platform); raises ``PermissionError``."""
    if is_platform_admin(staff):
        return None
    if not can_shop(authz_from_staff(staff), PERMISSION):
        raise PermissionError("دسترسی سرویس اضطراری ندارید")
    shop_id = shop_owner_id(staff)
    if not shop_id:
        raise PermissionError("محدودهٔ فروشگاه مشخص نیست")
    return int(shop_id)


def can_manage_emergencies(staff: dict) -> bool:
    try:
        emergency_scope(staff)
    except PermissionError:
        return False
    return True


def _actor(staff: dict) -> str:
    return str(staff.get("username") or staff.get("role") or "panel")[:64]


async def _desk_ui(session: AsyncSession, shop_id: int | None) -> dict:
    return await get_all_settings(session, reseller_id=shop_id) if shop_id else await get_all_settings(session)


def register_emergency_pages(app: FastAPI, *, render: Callable, require_staff: Callable, get_db: Callable) -> None:
    @app.get(PAGE, response_class=HTMLResponse)
    async def emergency_page(request: Request, staff: dict = Depends(require_staff),
                             session: AsyncSession = Depends(get_db)):
        try:
            shop_id = emergency_scope(staff)
        except PermissionError:
            return RedirectResponse("/home", status_code=303)
        before = request.query_params.get("before", "")
        rows = await list_emergencies(session, shop_id, before=int(before) if before.isdigit() else None)
        users = {int(u.id): u for u in await session.scalars(
            select(BotUser).where(BotUser.id.in_({int(r.user_id) for r in rows})))} if rows else {}
        services = {int(s.id): s for s in await session.scalars(
            select(UserService).where(UserService.id.in_({int(r.service_id) for r in rows})))} if rows else {}
        return render(request, "emergency.html", {
            "staff": staff, "rows": rows, "users": users, "services": services,
            "status_labels": STATUS_LABELS, "status_tones": STATUS_TONES,
            "next_before": rows[-1].id if len(rows) >= 50 else None,
            "flash_ok": request.query_params.get("ok"), "flash_err": request.query_params.get("err"),
        })

    @app.post(PAGE + "/{emergency_id}/decide")
    async def emergency_decide(emergency_id: int, staff: dict = Depends(require_staff),
                               session: AsyncSession = Depends(get_db),
                               action: str = Form(...), note: str = Form("")):
        try:
            shop_id = emergency_scope(staff)
        except PermissionError:
            return RedirectResponse("/home", status_code=303)
        try:
            if action == "approve":
                row = await approve_emergency(session, emergency_id, shop_id=shop_id, actor=_actor(staff),
                                              ui=await _desk_ui(session, shop_id))
            elif action == "reject":
                row = await reject_emergency(session, emergency_id, shop_id=shop_id, actor=_actor(staff), note=note)
            else:
                raise EmergencyError("کار نامعتبر است")
        except EmergencyError as exc:
            return RedirectResponse(f"{PAGE}?err={quote(str(exc))}", status_code=303)
        await tell_customer(session, row)
        return RedirectResponse(f"{PAGE}?ok={quote(STATUS_LABELS.get(row.status, row.status))}", status_code=303)
