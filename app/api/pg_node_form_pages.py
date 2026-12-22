"""The forms for creating and editing a PasarGuard node, loaded when opened."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import pg_pages
from app.api.pg_route_support import back_to, fragment_error, panel_error_text
from app.services.pasarguard import PasarGuardError
from app.services.pg_core_choices import core_choices
from app.services.pg_form_numbers import RESET_STRATEGIES
from app.services.pg_node_form import new_node_values, node_edit_payload, node_form_values
from app.services.pg_object_scope import assert_owned_node

NODES_PATH = "/pg/nodes"
NOT_ALLOWED = "نقش پاسارگارد شما اجازهٔ این کار را ندارد"
OUT_OF_SCOPE = "نود خارج از دسترسی شماست"


async def _owned_node(session: AsyncSession, staff: dict, node_id: int) -> tuple[Any, dict[str, Any]]:
    """The actor's own client and the node; ``ValueError`` when the node may not be edited."""
    if not pg_pages.staff_pg_action(staff, "nodes", "update"):
        raise ValueError(NOT_ALLOWED)
    client, _as_owner = await pg_pages._staff_pg(session, staff)
    node = await assert_owned_node(client, staff, node_id)
    if node is None:
        raise ValueError(OUT_OF_SCOPE)
    return client, node


def register_pg_node_form_pages(app: FastAPI, *, render: Callable, require_pg_perm: Callable, get_db: Callable) -> None:
    require_nodes_page = require_pg_perm("pg_nodes")

    async def node_form(request: Request, client: Any, staff: dict, node_id: int | None, values: dict) -> HTMLResponse:
        context = {"node_id": node_id, "values": values, "cores": await core_choices(client, staff),
                   "reset_strategies": RESET_STRATEGIES}
        return render(request, "_pg_node_form_body.html", context)

    @app.get("/pg/nodes/new", response_class=HTMLResponse)
    async def pg_node_new_form(
        request: Request,
        staff: dict = Depends(require_nodes_page),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        if not pg_pages.staff_pg_action(staff, "nodes", "create"):
            return fragment_error(NOT_ALLOWED)
        try:
            client, _as_owner = await pg_pages._staff_pg(session, staff)
        except (ValueError, PasarGuardError) as exc:
            return fragment_error(panel_error_text(exc))
        return await node_form(request, client, staff, None, new_node_values())

    @app.get("/pg/nodes/{node_id}/edit", response_class=HTMLResponse)
    async def pg_node_edit_form(
        node_id: int,
        request: Request,
        staff: dict = Depends(require_nodes_page),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        try:
            client, node = await _owned_node(session, staff, node_id)
        except (ValueError, PasarGuardError) as exc:
            return fragment_error(panel_error_text(exc))
        return await node_form(request, client, staff, node_id, node_form_values(node))

    @app.post("/pg/nodes/{node_id}/edit")
    async def pg_node_edit_save(
        node_id: int,
        request: Request,
        staff: dict = Depends(require_nodes_page),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        form = await request.form()
        try:
            client, node = await _owned_node(session, staff, node_id)
            payload = node_edit_payload(node, form)
            if payload:
                await client.modify_node(node_id, payload)
        except (ValueError, PasarGuardError) as exc:
            return back_to(NODES_PATH, err=panel_error_text(exc))
        return back_to(NODES_PATH, ok="نود ذخیره شد" if payload else "چیزی تغییر نکرده بود")
