"""The forms for creating and editing a PasarGuard user template, loaded when opened."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import pg_page_common
from app.api.pg_route_support import PANEL_FAILURES, back_to, fragment_error, panel_error_text
from app.services.pg_action_errors import NOTHING_CHANGED
from app.services.pg_form_numbers import RESET_STRATEGIES
from app.services.pg_object_edit import create_template, edit_template, load_template, require_pg_action
from app.services.pg_quota import load_staff_limit_snapshot
from app.services.pg_template_form import TemplateValues, template_group_choices, template_values

TEMPLATES_PATH = "/pg/templates"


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
            require_pg_action(staff, "templates", "create")
            client = await pg_page_common.staff_pg_client(session, staff)
            return await template_form(request, session, staff, client, None, TemplateValues())
        except PANEL_FAILURES as exc:
            return fragment_error(panel_error_text(exc))

    @app.get("/pg/templates/{template_id}/edit", response_class=HTMLResponse)
    async def pg_template_edit_form(
        template_id: int,
        request: Request,
        staff: dict = Depends(require_templates_page),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        try:
            client = await pg_page_common.staff_pg_client(session, staff)
            values = template_values(await load_template(client, staff, template_id))
            return await template_form(request, session, staff, client, template_id, values)
        except PANEL_FAILURES as exc:
            return fragment_error(panel_error_text(exc))

    @app.post("/pg/templates")
    async def pg_template_create(
        request: Request,
        staff: dict = Depends(require_templates_page),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        try:
            await create_template(session, await pg_page_common.staff_pg_client(session, staff), staff, await request.form())
        except PANEL_FAILURES as exc:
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
            form = await request.form()
            saved = await edit_template(session, await pg_page_common.staff_pg_client(session, staff), staff, template_id, form)
        except PANEL_FAILURES as exc:
            return back_to(TEMPLATES_PATH, err=panel_error_text(exc))
        return back_to(TEMPLATES_PATH, ok="تمپلیت ذخیره شد" if saved else NOTHING_CHANGED)
