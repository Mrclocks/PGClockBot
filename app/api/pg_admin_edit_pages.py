"""Edit a PasarGuard admin and reset its traffic, from the «ادمین‌ها» page (loaded when opened)."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import pg_pages
from app.api.pg_route_support import back_to, fragment_error, panel_error_text
from app.services.action_reasons import ReasonRequired, log_reasoned_action, reason_from_form
from app.services.pasarguard import PasarGuardError
from app.services.pg_admin_edit import AdminEditForm, load_editable_admin, reset_admin_traffic, save_admin_edit
from app.services.pg_role_ceiling import roles_within_creator

ADMINS_PATH = "/pg/admins"


def register_pg_admin_edit_pages(app: FastAPI, *, render: Callable, require_pg_perm: Callable, get_db: Callable) -> None:
    require_admins_page = require_pg_perm("pg_admins")

    @app.get("/pg/admins/{username}/edit", response_class=HTMLResponse)
    async def pg_admin_edit_form(
        username: str,
        request: Request,
        _staff: dict = Depends(require_admins_page),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        client = pg_pages.get_pg()
        try:
            target = await load_editable_admin(session, client, username)
            roles = await roles_within_creator(client, await client.get_admin_roles()) if target.can_update else []
        except (ValueError, PasarGuardError) as exc:
            return fragment_error(panel_error_text(exc))
        roles = [role for role in roles if not role.get("is_owner")]
        return render(request, "_pg_admin_edit_body.html", {"target": target, "roles": roles})

    @app.post("/pg/admins/{username}/edit")
    async def pg_admin_edit_save(
        username: str,
        request: Request,
        staff: dict = Depends(require_admins_page),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        form = await request.form()
        fields = AdminEditForm(
            role_raw=str(form.get("role_id") or ""),
            data_limit_gb=str(form.get("data_limit_gb") or ""),
            enabled=str(form.get("enabled") or "") == "1",
            password=str(form.get("password") or ""),
            note=str(form.get("note") or ""),
        )
        try:
            saved = await save_admin_edit(session, pg_pages.get_pg(), username, fields)
        except (ValueError, PasarGuardError) as exc:
            return back_to(ADMINS_PATH, err=panel_error_text(exc))
        if not saved.changed:
            return back_to(ADMINS_PATH, ok="چیزی تغییر نکرده بود")
        await log_reasoned_action(
            session, staff, action="pg_admin_edit", target_type="pg_admin", target_id=saved.admin_id,
            reason=f"{username}: {'، '.join(saved.changed)}",
        )
        return back_to(ADMINS_PATH, ok="ادمین ذخیره شد")

    @app.post("/pg/admins/{username}/reset-usage")
    async def pg_admin_reset_usage(
        username: str,
        request: Request,
        staff: dict = Depends(require_admins_page),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        try:
            reason = reason_from_form(await request.form())
            admin_id = await reset_admin_traffic(session, pg_pages.get_pg(), username)
        except (ReasonRequired, ValueError, PasarGuardError) as exc:
            return back_to(ADMINS_PATH, err=panel_error_text(exc))
        await log_reasoned_action(
            session, staff, action="pg_admin_reset_usage", target_type="pg_admin", target_id=admin_id, reason=reason
        )
        return back_to(ADMINS_PATH, ok="مصرف ادمین ریست شد")
