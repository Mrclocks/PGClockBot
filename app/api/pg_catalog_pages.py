"""PasarGuard templates, groups and hosts."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.pg_page_common import (
    _filter_groups,
    _filter_templates,
    _load_failure,
    _pg_ctx,
    _q,
    _staff_pg,
    staff_pg_client,
)
from app.api.pg_route_support import PANEL_FAILURES, back_to, panel_error_text
from app.services.numbers import normalize_number_text, parse_int
from app.services.pasarguard import (
    as_list,
)
from app.services.pg_access import (
    staff_pg_action,
)
from app.services.pg_inbound_list import inbound_tags
from app.services.pg_object_edit import save_group
from app.services.pg_quota import (
    PgQuotaError,
    assert_can_mutate_owned_users,
)

logger = logging.getLogger(__name__)


def _is_disabled(form: Mapping[str, Any]) -> bool:
    """The window has a «فعال» switch; one that was open before an update still posts the older «غیرفعال»."""
    return not form.get("is_enabled") if form.get("has_state") else bool(form.get("is_disabled"))


async def _save_group_form(
    session: AsyncSession, staff: dict, group_id: int | None, form: Mapping[str, Any], *, done: str
) -> RedirectResponse:
    tags = [str(value) for key, value in form.items() if str(key).startswith("tag_")]
    try:
        await save_group(session, await staff_pg_client(session, staff), staff, group_id, name=str(form.get("name") or ""),
                         tags=tags, is_disabled=_is_disabled(form))
    except PANEL_FAILURES as exc:
        return back_to("/pg/groups", err=panel_error_text(exc))
    return back_to("/pg/groups", ok=done)


def register_pg_catalog_pages(app: FastAPI, *, render, require_pg_perm, get_db) -> None:  # noqa: C901 - moved unchanged; simplifying it is separate work
    # ---- templates ----
    @app.get("/pg/templates", response_class=HTMLResponse)
    async def pg_templates(
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_templates")),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.pg_read import staff_pg_read_client

        err = request.query_params.get("err")
        load_err = ""
        ok = request.query_params.get("ok")
        templates, groups = [], []
        try:
            pg = await staff_pg_read_client(session, staff)
            templates_raw, groups_raw = await asyncio.gather(
                pg.get_user_templates(),
                pg.get_groups_simple(),
                return_exceptions=True,
            )
            if isinstance(templates_raw, list):
                templates = templates_raw
            elif isinstance(templates_raw, dict):
                templates = as_list(templates_raw, "templates") or []
            elif isinstance(templates_raw, Exception):
                raise templates_raw
            templates = _filter_templates(templates, staff)
            if isinstance(groups_raw, Exception):
                logger.warning(
                    "pg templates: PasarGuard groups fetch failed",
                    exc_info=groups_raw,
                )
                groups = []
            else:
                groups = _filter_groups(
                    groups_raw if isinstance(groups_raw, list) else [], staff
                )
        except Exception as e:
            load_err = _load_failure(e)
        return render(
            request,
            "pg_templates.html",
            _pg_ctx(
                staff,
                templates=templates,
                groups=groups,
                flash_err=err or (load_err if templates else None),
                load_err=load_err,
                flash_ok=ok,
                can_create=staff_pg_action(staff, "templates", "create"),
                can_update=staff_pg_action(staff, "templates", "update"),
                can_delete=staff_pg_action(staff, "templates", "delete"),
                active="pg_templates",
            ),
        )

    @app.post("/pg/templates/{template_id}/delete")
    async def pg_templates_delete(
        template_id: int,
        staff: dict = Depends(require_pg_perm("pg_templates")),
        session: AsyncSession = Depends(get_db),
    ):
        if not staff_pg_action(staff, "templates", "delete"):
            return RedirectResponse(f"/pg/templates?err={_q('اجازه حذف ندارید')}", status_code=303)
        from app.services.plans_catalog import template_allowed_for_staff

        if not template_allowed_for_staff(staff, template_id):
            return RedirectResponse(f"/pg/templates?err={_q('قالب خارج از دسترسی شماست')}", status_code=303)
        try:
            await assert_can_mutate_owned_users(staff, session=session)
        except PgQuotaError as qe:
            return RedirectResponse(f"/pg/templates?err={_q(qe.message)}", status_code=303)
        try:
            pg, _as_owner = await _staff_pg(session, staff)
            await pg.delete_user_template(template_id)
        except Exception as e:
            return RedirectResponse(f"/pg/templates?err={_q(panel_error_text(e))}", status_code=303)
        return RedirectResponse(f"/pg/templates?ok={_q('قالب حذف شد')}", status_code=303)

    # ---- groups ----
    @app.get("/pg/groups", response_class=HTMLResponse)
    async def pg_groups(
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_groups")),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.pg_read import staff_pg_read_client

        err = request.query_params.get("err")
        load_err = ""
        ok = request.query_params.get("ok")
        groups, tags = [], []
        edit_id = request.query_params.get("edit")
        edit_group = None
        try:
            pg = await staff_pg_read_client(session, staff)
            full = await pg.get_groups()
            groups = full if isinstance(full, list) else as_list(full, "groups")
            if not groups:
                groups = await pg.get_groups_simple()
            groups = _filter_groups([g for g in groups if isinstance(g, dict)], staff)
            tags = await inbound_tags(pg)
            if edit_id and normalize_number_text(str(edit_id)).isdigit():
                eid = parse_int(edit_id)
                from app.services.plans_catalog import groups_allowed_for_staff

                if groups_allowed_for_staff(staff, [eid]):
                    edit_group = await pg.get_group(eid)
                else:
                    err = err or "گروه خارج از دسترسی شماست"
        except Exception as e:
            load_err = _load_failure(e)
        return render(
            request,
            "pg_groups.html",
            _pg_ctx(
                staff,
                groups=groups,
                inbound_tags=tags,
                edit_group=edit_group,
                flash_err=err or (load_err if groups else None),
                load_err=load_err,
                flash_ok=ok,
                can_create=staff_pg_action(staff, "groups", "create"),
                can_update=staff_pg_action(staff, "groups", "update"),
                can_delete=staff_pg_action(staff, "groups", "delete"),
                active="pg_groups",
            ),
        )

    @app.post("/pg/groups")
    async def pg_groups_create(
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_groups")),
        session: AsyncSession = Depends(get_db),
    ):
        return await _save_group_form(session, staff, None, await request.form(), done="گروه ساخته شد")

    @app.post("/pg/groups/{group_id}/edit")
    async def pg_groups_edit(
        request: Request,
        group_id: int,
        staff: dict = Depends(require_pg_perm("pg_groups")),
        session: AsyncSession = Depends(get_db),
    ):
        return await _save_group_form(session, staff, group_id, await request.form(), done="گروه به‌روز شد")

    @app.post("/pg/groups/{group_id}/delete")
    async def pg_groups_delete(
        group_id: int,
        staff: dict = Depends(require_pg_perm("pg_groups")),
        session: AsyncSession = Depends(get_db),
    ):
        if not staff_pg_action(staff, "groups", "delete"):
            return RedirectResponse(f"/pg/groups?err={_q('اجازه حذف ندارید')}", status_code=303)
        from app.services.plans_catalog import groups_allowed_for_staff

        if not groups_allowed_for_staff(staff, [group_id]):
            return RedirectResponse(f"/pg/groups?err={_q('گروه خارج از دسترسی شماست')}", status_code=303)
        try:
            await assert_can_mutate_owned_users(staff, session=session)
        except PgQuotaError as qe:
            return RedirectResponse(f"/pg/groups?err={_q(qe.message)}", status_code=303)
        try:
            pg, _as_owner = await _staff_pg(session, staff)
            await pg.delete_group(group_id)
        except Exception as e:
            return RedirectResponse(f"/pg/groups?err={_q(panel_error_text(e))}", status_code=303)
        return RedirectResponse(f"/pg/groups?ok={_q('گروه حذف شد')}", status_code=303)

    # ---- hosts ----
    @app.get("/pg/hosts", response_class=HTMLResponse)
    async def pg_hosts(
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_hosts")),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.pg_read import staff_pg_read_client

        err = request.query_params.get("err")
        load_err = ""
        ok = request.query_params.get("ok")
        hosts = []
        try:
            pg = await staff_pg_read_client(session, staff)
            hosts = await pg.get_hosts()
        except Exception as e:
            load_err = _load_failure(e)
        return render(
            request,
            "pg_hosts.html",
            _pg_ctx(
                staff,
                hosts=hosts,
                flash_err=err or (load_err if hosts else None),
                load_err=load_err,
                flash_ok=ok,
                can_create=staff_pg_action(staff, "hosts", "create"),
                can_update=staff_pg_action(staff, "hosts", "update"),
                can_delete=staff_pg_action(staff, "hosts", "delete"),
                active="pg_hosts",
            ),
        )

    @app.post("/pg/hosts/{host_id}/toggle")
    async def pg_hosts_toggle(
        host_id: int,
        staff: dict = Depends(require_pg_perm("pg_hosts")),
        session: AsyncSession = Depends(get_db),
    ):
        if not staff_pg_action(staff, "hosts", "update"):
            return RedirectResponse(f"/pg/hosts?err={_q('اجازه ندارید')}", status_code=303)
        try:
            await assert_can_mutate_owned_users(staff, session=session)
        except PgQuotaError as qe:
            return RedirectResponse(f"/pg/hosts?err={_q(qe.message)}", status_code=303)
        try:
            pg, _as_owner = await _staff_pg(session, staff)
            from app.services.pg_object_scope import assert_owned_host

            host = await assert_owned_host(pg, staff, host_id)
            if host is None:
                return RedirectResponse(
                    f"/pg/hosts?err={_q('هاست خارج از دسترسی شماست')}", status_code=303
                )
            disabled = bool(host.get("is_disabled"))
            await pg.set_host_disabled(host_id, not disabled)
        except Exception as e:
            return RedirectResponse(f"/pg/hosts?err={_q(panel_error_text(e))}", status_code=303)
        return RedirectResponse(f"/pg/hosts?ok={_q('وضعیت هاست تغییر کرد')}", status_code=303)

    @app.post("/pg/hosts/{host_id}/delete")
    async def pg_hosts_delete(
        host_id: int,
        staff: dict = Depends(require_pg_perm("pg_hosts")),
        session: AsyncSession = Depends(get_db),
    ):
        if not staff_pg_action(staff, "hosts", "delete"):
            return RedirectResponse(f"/pg/hosts?err={_q('اجازه حذف ندارید')}", status_code=303)
        try:
            await assert_can_mutate_owned_users(staff, session=session)
        except PgQuotaError as qe:
            return RedirectResponse(f"/pg/hosts?err={_q(qe.message)}", status_code=303)
        try:
            pg, _as_owner = await _staff_pg(session, staff)
            from app.services.pg_object_scope import assert_owned_host

            if await assert_owned_host(pg, staff, host_id) is None:
                return RedirectResponse(
                    f"/pg/hosts?err={_q('هاست خارج از دسترسی شماست')}", status_code=303
                )
            await pg.delete_host(host_id)
        except Exception as e:
            return RedirectResponse(f"/pg/hosts?err={_q(panel_error_text(e))}", status_code=303)
        return RedirectResponse(f"/pg/hosts?ok={_q('هاست حذف شد')}", status_code=303)
