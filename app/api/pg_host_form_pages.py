"""The forms for creating and editing a PasarGuard host, loaded when opened."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import pg_pages
from app.api.pg_route_support import back_to, fragment_error, panel_error_text
from app.services import pg_host_form
from app.services.pasarguard import PasarGuardError
from app.services.pg_object_scope import assert_owned_host, inbound_tag_allowed
from app.services.pg_quota import PgQuotaError

HOSTS_PATH = "/pg/hosts"
NOT_ALLOWED = "نقش پاسارگارد شما اجازهٔ این کار را ندارد"
OUT_OF_SCOPE = "هاست خارج از دسترسی شماست"
BAD_INBOUND = "اینباند انتخاب‌شده نامعتبر است"
FAILURES = (ValueError, PasarGuardError, PgQuotaError)


async def _client_for(session: AsyncSession, staff: dict, action: str) -> Any:
    if not pg_pages.staff_pg_action(staff, "hosts", action):
        raise ValueError(NOT_ALLOWED)
    client, _as_owner = await pg_pages._staff_pg(session, staff)
    return client


async def _owned_host(session: AsyncSession, staff: dict, host_id: int) -> tuple[Any, dict[str, Any]]:
    """The actor's own client and the host; ``ValueError`` when the host may not be edited."""
    client = await _client_for(session, staff, "update")
    host = await assert_owned_host(client, staff, host_id)
    if host is None:
        raise ValueError(OUT_OF_SCOPE)
    return client, host


async def _check_inbound(client: Any, tag: str) -> None:
    """The form submits a tag as text; only one of this account's inbounds is taken."""
    if not inbound_tag_allowed(tag, set(pg_pages._inbound_tags(await client.get_inbounds()))):
        raise ValueError(BAD_INBOUND)


async def _create(session: AsyncSession, staff: dict, form: Any) -> None:
    client = await _client_for(session, staff, "create")
    await pg_pages.assert_can_mutate_owned_users(staff, session=session)
    payload = pg_host_form.host_create_payload(form)
    await _check_inbound(client, payload["inbound_tag"])
    await client.create_host(payload)


async def _edit(session: AsyncSession, staff: dict, host_id: int, form: Any) -> None:
    client, host = await _owned_host(session, staff, host_id)
    await pg_pages.assert_can_mutate_owned_users(staff, session=session)
    changes = pg_host_form.host_changes(form, host)
    await _check_inbound(client, changes["inbound_tag"])
    await client.modify_host(host_id, pg_host_form.host_edit_payload(host, changes))


def register_pg_host_form_pages(app: FastAPI, *, render: Callable, require_pg_perm: Callable, get_db: Callable) -> None:
    require_hosts_page = require_pg_perm("pg_hosts")

    async def host_form(
        request: Request, client: Any, host_id: int | None, values: pg_host_form.HostValues
    ) -> HTMLResponse:
        context = {"host_id": host_id, "values": values, "options": pg_host_form,
                   "inbound_tags": pg_pages._inbound_tags(await client.get_inbounds())}
        return render(request, "_pg_host_form_body.html", context)

    @app.get("/pg/hosts/new", response_class=HTMLResponse)
    async def pg_host_new_form(
        request: Request,
        staff: dict = Depends(require_hosts_page),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        try:
            client = await _client_for(session, staff, "create")
            return await host_form(request, client, None, pg_host_form.HostValues())
        except FAILURES as exc:
            return fragment_error(panel_error_text(exc))

    @app.get("/pg/hosts/{host_id}/edit", response_class=HTMLResponse)
    async def pg_host_edit_form(
        host_id: int,
        request: Request,
        staff: dict = Depends(require_hosts_page),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        try:
            client, host = await _owned_host(session, staff, host_id)
            return await host_form(request, client, host_id, pg_host_form.host_values(host))
        except FAILURES as exc:
            return fragment_error(panel_error_text(exc))

    @app.post("/pg/hosts")
    async def pg_host_create(
        request: Request,
        staff: dict = Depends(require_hosts_page),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        try:
            await _create(session, staff, await request.form())
        except FAILURES as exc:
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
            await _edit(session, staff, host_id, await request.form())
        except FAILURES as exc:
            return back_to(HOSTS_PATH, err=panel_error_text(exc))
        return back_to(HOSTS_PATH, ok="هاست ذخیره شد")
