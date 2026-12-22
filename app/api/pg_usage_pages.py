"""Traffic charts of a PasarGuard user, node or admin, loaded when opened from their lists."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import pg_pages
from app.api.pg_route_support import fragment_error, panel_error_text
from app.services.pasarguard import PasarGuardError
from app.services.pg_admin_visibility import AdminScope, admin_in_scope
from app.services.pg_role_ceiling import load_creator_ceiling
from app.services.pg_usage_chart import usage_charts, usage_query

NOT_ALLOWED = "نقش پاسارگارد شما اجازهٔ این کار را ندارد"
OUT_OF_SCOPE = "این کاربر خارج از دسترسی شماست"
ADMIN_OUT_OF_SCOPE = "این ادمین خارج از دسترسی شماست"


async def _user_usage(session: AsyncSession, staff: dict, user_id: int) -> tuple[str, Any]:
    user = await pg_pages._assert_owned_user(staff, user_id, session=session)
    if user is None:
        raise ValueError(OUT_OF_SCOPE)
    client, _as_owner = await pg_pages._staff_pg(session, staff)
    return str(user.get("username") or user_id), await client.get_user_usage(user_id, **usage_query())


async def _node_usage(session: AsyncSession, staff: dict, node_id: int) -> tuple[str, Any]:
    if not pg_pages.staff_pg_action(staff, "nodes", "stats"):
        raise ValueError(NOT_ALLOWED)
    client, _as_owner = await pg_pages._staff_pg(session, staff)
    return "", await client.get_node_usage(node_id, **usage_query())


async def _admin_usage(session: AsyncSession, username: str) -> tuple[str, Any]:
    client = pg_pages.get_pg()
    ceiling = await load_creator_ceiling(client)
    scope = AdminScope(sees_every_admin=ceiling.is_owner, viewer_username=ceiling.username)
    if not await admin_in_scope(session, scope, username.strip().lower()):
        raise ValueError(ADMIN_OUT_OF_SCOPE)
    return username, await client.get_admin_usage(username, **usage_query())


def register_pg_usage_pages(app: FastAPI, *, render: Callable, require_pg_perm: Callable, get_db: Callable) -> None:
    async def show(request: Request, reading: Any) -> HTMLResponse:
        try:
            name, answer = await reading
        except (ValueError, PasarGuardError) as exc:
            return fragment_error(panel_error_text(exc))
        return render(request, "_pg_usage_body.html", {"name": name, "charts": usage_charts(answer)})

    @app.get("/pg/users/{user_id}/usage", response_class=HTMLResponse)
    async def pg_user_usage(
        user_id: int, request: Request, staff: dict = Depends(require_pg_perm("pg_users")),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        return await show(request, _user_usage(session, staff, user_id))

    @app.get("/pg/nodes/{node_id}/usage", response_class=HTMLResponse)
    async def pg_node_usage(
        node_id: int, request: Request, staff: dict = Depends(require_pg_perm("pg_nodes")),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        return await show(request, _node_usage(session, staff, node_id))

    @app.get("/pg/admins/{username}/usage", response_class=HTMLResponse)
    async def pg_admin_usage(
        username: str, request: Request, _staff: dict = Depends(require_pg_perm("pg_admins")),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        return await show(request, _admin_usage(session, username))
