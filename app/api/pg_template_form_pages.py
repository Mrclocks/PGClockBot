"""The forms for creating and editing a PasarGuard user template, loaded when opened."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import pg_pages
from app.api.pg_route_support import back_to, fragment_error, panel_error_text
from app.services.pasarguard import PasarGuardError
from app.services.pg_form_numbers import RESET_STRATEGIES
from app.services.pg_quota import PgQuotaError, assert_template_within_limits, load_staff_limit_snapshot
from app.services.pg_template_form import (
    TemplateValues,
    checked_group_ids,
    template_create_payload,
    template_edit_payload,
    template_group_choices,
    template_values,
)
from app.services.plans_catalog import template_allowed_for_staff

TEMPLATES_PATH = "/pg/templates"
NOT_ALLOWED = "نقش پاسارگارد شما اجازهٔ این کار را ندارد"
OUT_OF_SCOPE = "تمپلیت خارج از دسترسی شماست"
FAILURES = (ValueError, PasarGuardError, PgQuotaError)


async def _client_for(session: AsyncSession, staff: dict, action: str, template_id: int | None = None) -> Any:
    """The actor's own client; ``ValueError`` when the role or its template list does not allow this."""
    if not pg_pages.staff_pg_action(staff, "templates", action):
        raise ValueError(NOT_ALLOWED)
    if template_id is not None and not template_allowed_for_staff(staff, template_id):
        raise ValueError(OUT_OF_SCOPE)
    client, _as_owner = await pg_pages._staff_pg(session, staff)
    return client


async def _create(session: AsyncSession, staff: dict, form: Any) -> None:
    client = await _client_for(session, staff, "create")
    await pg_pages.assert_can_mutate_owned_users(staff, session=session)
    payload = template_create_payload(form)
    checked_group_ids(payload, {int(group["id"]) for group in await template_group_choices(client, staff)})
    await assert_template_within_limits(staff, payload, session=session, client=client)
    await client.create_user_template(payload)


async def _edit(session: AsyncSession, staff: dict, template_id: int, form: Any) -> bool:
    """Save the changes; ``False`` when there were none."""
    client = await _client_for(session, staff, "update", template_id)
    await pg_pages.assert_can_mutate_owned_users(staff, session=session)
    template = await client.get_user_template(template_id)
    offered = {int(group["id"]) for group in await template_group_choices(client, staff)}
    payload = template_edit_payload(template, form, offered)
    if not payload:
        return False
    checked_group_ids(payload, offered, template_values(template).group_ids)
    await assert_template_within_limits(staff, payload, session=session, client=client)
    await client.modify_user_template(template_id, payload)
    return True


def register_pg_template_form_pages(
    app: FastAPI, *, render: Callable, require_pg_perm: Callable, get_db: Callable
) -> None:
    require_templates_page = require_pg_perm("pg_templates")

    async def template_form(
        request: Request, session: AsyncSession, staff: dict, client: Any, template_id: int | None, values: TemplateValues
    ) -> HTMLResponse:
        context = {
            "template_id": template_id,
            "values": values,
            "groups": await template_group_choices(client, staff),
            "reset_strategies": RESET_STRATEGIES,
            "limits": await load_staff_limit_snapshot(staff, session=session, client=client),
        }
        return render(request, "_pg_template_form_body.html", context)

    @app.get("/pg/templates/new", response_class=HTMLResponse)
    async def pg_template_new_form(
        request: Request,
        staff: dict = Depends(require_templates_page),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        try:
            client = await _client_for(session, staff, "create")
            return await template_form(request, session, staff, client, None, TemplateValues())
        except FAILURES as exc:
            return fragment_error(panel_error_text(exc))

    @app.get("/pg/templates/{template_id}/edit", response_class=HTMLResponse)
    async def pg_template_edit_form(
        template_id: int,
        request: Request,
        staff: dict = Depends(require_templates_page),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        try:
            client = await _client_for(session, staff, "update", template_id)
            values = template_values(await client.get_user_template(template_id))
            return await template_form(request, session, staff, client, template_id, values)
        except FAILURES as exc:
            return fragment_error(panel_error_text(exc))

    @app.post("/pg/templates")
    async def pg_template_create(
        request: Request,
        staff: dict = Depends(require_templates_page),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        try:
            await _create(session, staff, await request.form())
        except FAILURES as exc:
            return back_to(TEMPLATES_PATH, err=panel_error_text(exc))
        return back_to(TEMPLATES_PATH, ok="تمپلیت ساخته شد")

    @app.post("/pg/templates/{template_id}/edit")
    async def pg_template_edit_save(
        template_id: int,
        request: Request,
        staff: dict = Depends(require_templates_page),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        try:
            saved = await _edit(session, staff, template_id, await request.form())
        except FAILURES as exc:
            return back_to(TEMPLATES_PATH, err=panel_error_text(exc))
        return back_to(TEMPLATES_PATH, ok="تمپلیت ذخیره شد" if saved else "چیزی تغییر نکرده بود")
