"""The forms for creating and editing a PasarGuard node, loaded when opened."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import pg_page_common
from app.api.pg_route_support import PANEL_FAILURES, back_to, fragment_error, panel_error_text
from app.services.pg_action_errors import NOTHING_CHANGED
from app.services.pg_core_choices import core_choices
from app.services.pg_form_numbers import RESET_STRATEGIES
from app.services.pg_node_form import new_node_values, node_form_values
from app.services.pg_object_edit import edit_node, load_node, node_certificate_optional, require_pg_action

NODES_PATH = "/pg/nodes"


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
        try:
            require_pg_action(staff, "nodes", "create")
            client = await pg_page_common.staff_pg_client(session, staff)
        except PANEL_FAILURES as exc:
            return fragment_error(panel_error_text(exc))
        values = new_node_values(certificate_optional=await node_certificate_optional(client))
        return await node_form(request, client, staff, None, values)

    @app.get("/pg/nodes/{node_id}/edit", response_class=HTMLResponse)
    async def pg_node_edit_form(
        node_id: int,
        request: Request,
        staff: dict = Depends(require_nodes_page),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        try:
            client = await pg_page_common.staff_pg_client(session, staff)
            node = await load_node(client, staff, node_id)
        except PANEL_FAILURES as exc:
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
            client = await pg_page_common.staff_pg_client(session, staff)
            saved = await edit_node(client, staff, node_id, form)
        except PANEL_FAILURES as exc:
            return back_to(NODES_PATH, err=panel_error_text(exc))
        return back_to(NODES_PATH, ok="نود ذخیره شد" if saved else NOTHING_CHANGED)
