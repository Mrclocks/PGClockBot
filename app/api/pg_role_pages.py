"""«نقش‌ها»: PasarGuard roles with their permissions and limits, for the panel's owner only."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import pg_pages
from app.api.pg_route_support import back_to, fragment_error, panel_error_text
from app.services import pg_role_form as role_form
from app.services.action_reasons import ReasonRequired, log_reasoned_action, reason_from_form
from app.services.pasarguard import PasarGuardError
from app.services.pg_role_admin import (
    OWNER_ONLY,
    create_role,
    delete_role,
    edit_role,
    list_roles,
    load_choices,
    load_editable_role,
    load_new_role,
)
from app.services.pg_user_scope import is_full_pg_owner
from app.services.shop_scope import is_platform_admin

ADMINS_PATH = "/pg/admins"
ROLES_PATH = "/pg/roles"
FAILURES = (ReasonRequired, ValueError, PasarGuardError)


def may_manage_roles(staff: dict) -> bool:
    """Only the platform's own account, and only while it is the PasarGuard owner."""
    return is_platform_admin(staff) and is_full_pg_owner(staff)


def _changes_text(name: str, change: Mapping[str, Any]) -> str:
    labels = dict.fromkeys(role_form.SECTION_LABELS.get(key, "رفتار با حجم پر یا غیرفعال") for key in change)
    return f"{name}: {'، '.join(labels)}"


def register_pg_role_pages(app: FastAPI, *, render: Callable, require_pg_perm: Callable, get_db: Callable) -> None:
    # The admins page key is the one no shop, representative or limited staff account can hold.
    require_owner_page = require_pg_perm("pg_admins")
    _register_views(app, render=render, require_owner_page=require_owner_page)
    _register_actions(app, require_owner_page=require_owner_page, get_db=get_db)


def _register_views(app: FastAPI, *, render: Callable, require_owner_page: Callable) -> None:
    async def show_form(request: Request, role_id: int | None) -> HTMLResponse:
        client = pg_pages.get_pg()
        try:
            role = await load_editable_role(client, role_id) if role_id is not None else await load_new_role(client)
            choices = await load_choices(client)
        except (ValueError, PasarGuardError) as exc:
            return fragment_error(panel_error_text(exc))
        return render(request, "_pg_role_form_body.html", {
            "role": role, "role_id": role_id, "choices": choices, "f": role_form,
            "stamp": role_form.role_stamp(role) if role else "",
        })

    @app.get(ROLES_PATH, response_class=HTMLResponse)
    async def pg_roles_page(
        request: Request, ok: str = "", err: str = "", staff: dict = Depends(require_owner_page)
    ):
        if not may_manage_roles(staff):
            return back_to(ADMINS_PATH, err=OWNER_ONLY)
        roles: list[dict[str, Any]] = []
        try:
            roles = await list_roles(pg_pages.get_pg())
        except (ValueError, PasarGuardError) as exc:
            err = err or panel_error_text(exc)
        return render(request, "pg_roles.html", {
            "roles": roles, "staff": staff, "flash_ok": ok, "flash_err": err, "active": "pg_admins",
        })

    @app.get(ROLES_PATH + "/new", response_class=HTMLResponse)
    async def pg_role_new(request: Request, staff: dict = Depends(require_owner_page)) -> HTMLResponse:
        return await show_form(request, None) if may_manage_roles(staff) else fragment_error(OWNER_ONLY)

    @app.get(ROLES_PATH + "/{role_id:int}/edit", response_class=HTMLResponse)
    async def pg_role_edit(role_id: int, request: Request, staff: dict = Depends(require_owner_page)) -> HTMLResponse:
        return await show_form(request, role_id) if may_manage_roles(staff) else fragment_error(OWNER_ONLY)


def _register_actions(app: FastAPI, *, require_owner_page: Callable, get_db: Callable) -> None:
    @app.post(ROLES_PATH)
    async def pg_role_create(
        request: Request, staff: dict = Depends(require_owner_page), session: AsyncSession = Depends(get_db)
    ) -> RedirectResponse:
        if not may_manage_roles(staff):
            return back_to(ADMINS_PATH, err=OWNER_ONLY)
        form = await request.form()
        try:
            created = await create_role(pg_pages.get_pg(), form)
        except FAILURES as exc:
            return back_to(ROLES_PATH, err=panel_error_text(exc))
        await log_reasoned_action(
            session, staff, action="pg_role_create", target_type="pg_role", target_id=created.get("id"),
            reason=str(form.get("name") or "").strip(),
        )
        return back_to(ROLES_PATH, ok="نقش ساخته شد")

    @app.post(ROLES_PATH + "/{role_id:int}/edit")
    async def pg_role_save(
        role_id: int, request: Request, staff: dict = Depends(require_owner_page),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        if not may_manage_roles(staff):
            return back_to(ADMINS_PATH, err=OWNER_ONLY)
        form = await request.form()
        try:
            change = await edit_role(pg_pages.get_pg(), role_id, form)
        except FAILURES as exc:
            return back_to(ROLES_PATH, err=panel_error_text(exc))
        if not change:
            return back_to(ROLES_PATH, ok="چیزی تغییر نکرده بود")
        await log_reasoned_action(
            session, staff, action="pg_role_edit", target_type="pg_role", target_id=role_id,
            reason=_changes_text(str(form.get("name") or "").strip(), change),
        )
        return back_to(ROLES_PATH, ok="نقش ذخیره شد و برای همهٔ ادمین‌هایش اعمال می‌شود")

    @app.post(ROLES_PATH + "/{role_id:int}/delete")
    async def pg_role_delete(
        role_id: int, request: Request, staff: dict = Depends(require_owner_page),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        if not may_manage_roles(staff):
            return back_to(ADMINS_PATH, err=OWNER_ONLY)
        try:
            reason = reason_from_form(await request.form())
            name = await delete_role(session, pg_pages.get_pg(), role_id)
        except FAILURES as exc:
            return back_to(ROLES_PATH, err=panel_error_text(exc))
        await log_reasoned_action(
            session, staff, action="pg_role_delete", target_type="pg_role", target_id=role_id,
            reason=f"{name}: {reason}"[:255],
        )
        return back_to(ROLES_PATH, ok="نقش حذف شد")
