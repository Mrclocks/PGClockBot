"""The registered devices of a PasarGuard user, loaded when opened from the users page."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import pg_pages
from app.api.pg_route_support import back_to, fragment_error, panel_error_text
from app.services.action_reasons import log_reasoned_action, reason_from_form
from app.services.pasarguard import PasarGuardError
from app.services.pg_quota import PgQuotaError, assert_can_mutate_owned_users
from app.services.pg_user_devices import load_user_devices, remove_device
from app.services.pg_user_list import PG_USERS_PATH

NOT_ALLOWED = "نقش پاسارگارد شما اجازهٔ این کار را ندارد"
OUT_OF_SCOPE = "این کاربر خارج از دسترسی شماست"


async def _owned_user(session: AsyncSession, staff: dict, user_id: int, action: str) -> tuple[Any, dict[str, Any]]:
    """The actor's own client and the user; ``ValueError`` when the role or the user is not theirs."""
    if not pg_pages.staff_pg_action(staff, "hwids", action):
        raise ValueError(NOT_ALLOWED)
    user = await pg_pages._assert_owned_user(staff, user_id, session=session)
    if user is None:
        raise ValueError(OUT_OF_SCOPE)
    client, _as_owner = await pg_pages._staff_pg(session, staff)
    return client, user


async def _removable(session: AsyncSession, staff: dict, user_id: int) -> Any:
    client, _user = await _owned_user(session, staff, user_id, "delete")
    try:
        await assert_can_mutate_owned_users(staff, session=session)
    except PgQuotaError as exc:
        raise ValueError(exc.message) from exc
    return client


def register_pg_user_device_pages(app: FastAPI, *, render: Callable, require_pg_perm: Callable, get_db: Callable) -> None:
    require_users_page = require_pg_perm("pg_users")

    @app.get("/pg/users/{user_id}/devices", response_class=HTMLResponse)
    async def pg_user_devices(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_users_page),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        try:
            client, user = await _owned_user(session, staff, user_id, "read")
            listing = await load_user_devices(client, user)
        except (ValueError, PasarGuardError) as exc:
            return fragment_error(panel_error_text(exc))
        can_remove = pg_pages.staff_pg_action(staff, "hwids", "delete")
        return render(request, "_pg_user_devices_body.html", {"listing": listing, "can_remove": can_remove})

    @app.post("/pg/users/{user_id}/devices/{device_id}/delete")
    async def pg_user_device_delete(
        user_id: int,
        device_id: int,
        request: Request,
        staff: dict = Depends(require_users_page),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        try:
            reason = reason_from_form(await request.form())
            device = await remove_device(await _removable(session, staff, user_id), user_id, device_id)
        except (ValueError, PasarGuardError) as exc:
            return back_to(PG_USERS_PATH, err=panel_error_text(exc))
        await log_reasoned_action(
            session, staff, action="pg_user_device_delete", target_type="pg_user", target_id=user_id, reason=reason
        )
        return back_to(PG_USERS_PATH, ok=f"دستگاه «{device.name}» حذف شد")

    @app.post("/pg/users/{user_id}/devices/reset")
    async def pg_user_devices_reset(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_users_page),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        try:
            reason = reason_from_form(await request.form())
            client = await _removable(session, staff, user_id)
            await client.reset_user_hwids(user_id)
        except (ValueError, PasarGuardError) as exc:
            return back_to(PG_USERS_PATH, err=panel_error_text(exc))
        await log_reasoned_action(
            session, staff, action="pg_user_devices_reset", target_type="pg_user", target_id=user_id, reason=reason
        )
        return back_to(PG_USERS_PATH, ok="همهٔ دستگاه‌های کاربر حذف شد")
