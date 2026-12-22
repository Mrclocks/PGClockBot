"""Hand a PasarGuard user to another admin (platform account only; loaded when opened)."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import pg_pages
from app.api.pg_route_support import back_to, fragment_error, panel_error_text
from app.services.action_reasons import ReasonRequired, log_reasoned_action, reason_from_form
from app.services.pasarguard import PasarGuardError
from app.services.pg_user_owner import NOT_ALLOWED, change_owner, load_owner_change
from app.services.shop_scope import is_platform_admin

USERS_PATH = "/pg/users"


def may_change_owner(staff: dict) -> bool:
    """The platform's own account, with ``users.set_owner`` in its PasarGuard role."""
    return is_platform_admin(staff) and pg_pages.staff_pg_action(staff, "users", "set_owner")


def register_pg_user_owner_pages(app: FastAPI, *, render: Callable, require_pg_perm: Callable, get_db: Callable) -> None:
    require_users_page = require_pg_perm("pg_users")

    @app.get("/pg/users/{user_id}/owner", response_class=HTMLResponse)
    async def pg_user_owner_form(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_users_page),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        if not may_change_owner(staff):
            return fragment_error(NOT_ALLOWED)
        try:
            user = await pg_pages._assert_owned_user(staff, user_id, session=session)
            change = await load_owner_change(session, pg_pages.get_pg(), user)
        except (ValueError, PasarGuardError) as exc:
            return fragment_error(panel_error_text(exc))
        return render(request, "_pg_user_owner_body.html", {"change": change})

    @app.post("/pg/users/{user_id}/owner")
    async def pg_user_owner_save(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_users_page),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        if not may_change_owner(staff):
            return back_to(USERS_PATH, err=NOT_ALLOWED)
        form = await request.form()
        try:
            reason = reason_from_form(form)
            user = await pg_pages._assert_owned_user(staff, user_id, session=session)
            owner = await change_owner(session, pg_pages.get_pg(), user, str(form.get("admin_username") or ""))
        except (ReasonRequired, ValueError, PasarGuardError) as exc:
            return back_to(USERS_PATH, err=panel_error_text(exc))
        await log_reasoned_action(
            session, staff, action="pg_user_set_owner", target_type="pg_user", target_id=user_id, reason=reason
        )
        return back_to(USERS_PATH, ok=f"مالک کاربر به «{owner}» تغییر کرد")
