"""«رزرو بسته»: one desk's service reservations, newest first, with a refund for an open one."""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, UserService
from app.services.authz import authz_from_staff, can_shop
from app.services.service_reservation_settings import CLOSED_LABELS, STATUS_LABELS
from app.services.service_reservations import STAFF_LIST_LIMIT, list_reservations, staff_cancel_reservation
from app.services.shop_scope import is_platform_admin, shop_owner_id

PAGE = "/reservations"
PERMISSION = "reservations"
STATUS_TONES = {"reserved": "pending", "activating": "pending", "done": "approved", "failed": "rejected",
                "cancelled": "rejected"}


def reservation_scope(staff: dict) -> int | None:
    """The desk the caller manages (``None`` = the platform); raises ``PermissionError``."""
    if is_platform_admin(staff):
        return None
    if not can_shop(authz_from_staff(staff), PERMISSION):
        raise PermissionError("دسترسی رزرو بسته ندارید")
    shop_id = shop_owner_id(staff)
    if not shop_id:
        raise PermissionError("محدودهٔ فروشگاه مشخص نیست")
    return int(shop_id)


def can_manage_reservations(staff: dict) -> bool:
    try:
        reservation_scope(staff)
    except PermissionError:
        return False
    return True


def register_reservation_pages(app: FastAPI, *, render: Callable, require_staff: Callable, get_db: Callable) -> None:
    @app.get(PAGE, response_class=HTMLResponse)
    async def reservations_page(request: Request, staff: dict = Depends(require_staff),
                                session: AsyncSession = Depends(get_db)):
        try:
            shop_id = reservation_scope(staff)
        except PermissionError:
            return RedirectResponse("/home", status_code=303)
        before = request.query_params.get("before", "")
        rows = await list_reservations(session, shop_id, before=int(before) if before.isdigit() and len(before) <= 10 else None)
        user_ids = {int(r.user_id) for r in rows}
        service_ids = {int(r.service_id) for r in rows if r.service_id}
        users = {int(u.id): u for u in await session.scalars(select(BotUser).where(BotUser.id.in_(user_ids)))} if user_ids else {}
        services = {int(s.id): s for s in await session.scalars(
            select(UserService).where(UserService.id.in_(service_ids)))} if service_ids else {}
        return render(request, "reservations.html", {
            "staff": staff, "rows": rows, "users": users, "services": services,
            "status_labels": STATUS_LABELS, "status_tones": STATUS_TONES, "closed_labels": CLOSED_LABELS,
            "next_before": rows[-1].id if len(rows) >= STAFF_LIST_LIMIT else None,
            "flash_ok": request.query_params.get("ok"), "flash_err": request.query_params.get("err"),
        })

    @app.post(PAGE + "/{reservation_id}/cancel")
    async def reservation_cancel(reservation_id: int, staff: dict = Depends(require_staff),
                                 session: AsyncSession = Depends(get_db)):
        try:
            shop_id = reservation_scope(staff)
        except PermissionError:
            return RedirectResponse("/home", status_code=303)
        try:
            await staff_cancel_reservation(session, reservation_id, shop_id=shop_id)
        except ValueError as exc:
            # The service raises only its own fixed Persian messages.
            await session.rollback()
            return RedirectResponse(f"{PAGE}?err={quote(str(exc))}", status_code=303)
        return RedirectResponse(f"{PAGE}?ok={quote('رزرو لغو و مبلغ به کیف پول مشتری برگردانده شد')}", status_code=303)
