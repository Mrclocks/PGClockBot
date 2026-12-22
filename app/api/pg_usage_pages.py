"""Traffic charts of a PasarGuard node or admin, loaded when opened from their lists."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import pg_pages
from app.api.pg_route_support import PANEL_FAILURES, fragment_error, panel_error_text
from app.services.pg_usage_chart import read_admin_usage, read_node_usage, usage_charts


async def _node_usage(session: AsyncSession, staff: dict, node_id: int) -> tuple[str, Any]:
    client, _as_owner = await pg_pages._staff_pg(session, staff)
    return await read_node_usage(client, staff, node_id)


async def _admin_usage(session: AsyncSession, username: str) -> tuple[str, Any]:
    return username, await read_admin_usage(session, pg_pages.get_pg(), username)


def register_pg_usage_pages(app: FastAPI, *, render: Callable, require_pg_perm: Callable, get_db: Callable) -> None:
    async def show(request: Request, reading: Any) -> HTMLResponse:
        try:
            name, answer = await reading
        except PANEL_FAILURES as exc:
            return fragment_error(panel_error_text(exc))
        return render(request, "_pg_usage_body.html", {"name": name, "charts": usage_charts(answer)})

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
