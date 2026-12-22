"""The forms for creating and editing a PasarGuard host, loaded when opened."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import pg_pages
from app.api.pg_route_support import PANEL_FAILURES, back_to, fragment_error, panel_error_text
from app.services import pg_host_form
from app.services.pg_inbound_list import inbound_tags
from app.services.pg_object_edit import create_host, edit_host, load_host, require_pg_action

HOSTS_PATH = "/pg/hosts"


async def _client(session: AsyncSession, staff: dict) -> Any:
    client, _as_owner = await pg_pages._staff_pg(session, staff)
    return client


def register_pg_host_form_pages(app: FastAPI, *, render: Callable, require_pg_perm: Callable, get_db: Callable) -> None:
    require_hosts_page = require_pg_perm("pg_hosts")

    async def host_form(
        request: Request, client: Any, host_id: int | None, values: pg_host_form.HostValues
    ) -> HTMLResponse:
        context = {"host_id": host_id, "values": values, "options": pg_host_form,
                   "inbound_tags": await inbound_tags(client)}
        return render(request, "_pg_host_form_body.html", context)

    @app.get("/pg/hosts/new", response_class=HTMLResponse)
    async def pg_host_new_form(
        request: Request,
        staff: dict = Depends(require_hosts_page),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        try:
            require_pg_action(staff, "hosts", "create")
            client = await _client(session, staff)
            return await host_form(request, client, None, pg_host_form.HostValues())
        except PANEL_FAILURES as exc:
            return fragment_error(panel_error_text(exc))

    @app.get("/pg/hosts/{host_id}/edit", response_class=HTMLResponse)
    async def pg_host_edit_form(
        host_id: int,
        request: Request,
        staff: dict = Depends(require_hosts_page),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        try:
            client = await _client(session, staff)
            host = await load_host(client, staff, host_id)
            return await host_form(request, client, host_id, pg_host_form.host_values(host))
        except PANEL_FAILURES as exc:
            return fragment_error(panel_error_text(exc))

    @app.post("/pg/hosts")
    async def pg_host_create(
        request: Request,
        staff: dict = Depends(require_hosts_page),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        try:
            await create_host(session, await _client(session, staff), staff, await request.form())
        except PANEL_FAILURES as exc:
            return back_to(HOSTS_PATH, err=panel_error_text(exc))
        return back_to(HOSTS_PATH, ok="هاست ساخته شد")

    @app.post("/pg/hosts/{host_id}/edit")
    async def pg_host_edit_save(
        host_id: int,
        request: Request,
        staff: dict = Depends(require_hosts_page),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        try:
            await edit_host(session, await _client(session, staff), staff, host_id, await request.form())
        except PANEL_FAILURES as exc:
            return back_to(HOSTS_PATH, err=panel_error_text(exc))
        return back_to(HOSTS_PATH, ok="هاست ذخیره شد")
