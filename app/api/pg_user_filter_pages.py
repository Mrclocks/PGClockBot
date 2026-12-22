"""The filter form of the PasarGuard users page, loaded when opened so the list itself reads nothing more."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from http import HTTPStatus

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.pg_route_support import PANEL_FAILURES, fragment_error, panel_error_text
from app.services.pasarguard import PasarGuardClient, PasarGuardError
from app.services.pg_read import PgReadDenied, staff_pg_read_client
from app.services.pg_user_list import may_filter_by_admin, parse_pg_user_query
from app.services.plans_catalog import filter_groups_for_staff


async def _admin_names(client: PasarGuardClient, staff: dict) -> list[str] | None:
    if not may_filter_by_admin(staff):
        return None
    return sorted(str(row["username"]) for row in await client.get_admins_simple() if row.get("username"))


async def _groups(client: PasarGuardClient, staff: dict) -> list[dict]:
    """The groups to offer; a role that may not list groups filters by the rest."""
    try:
        return filter_groups_for_staff(await client.get_groups_simple(), staff)
    except PasarGuardError as exc:
        if exc.status_code != HTTPStatus.FORBIDDEN:
            raise
        return []


def register_pg_user_filter_pages(app: FastAPI, *, render: Callable, require_pg_perm: Callable, get_db: Callable) -> None:
    @app.get("/pg/users/filter", response_class=HTMLResponse)
    async def pg_user_filter_form(
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_users")),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        try:
            client = await staff_pg_read_client(session, staff)
            groups, admins = await asyncio.gather(_groups(client, staff), _admin_names(client, staff))
        except PgReadDenied as exc:
            return fragment_error(exc.message)
        except PANEL_FAILURES as exc:
            return fragment_error(panel_error_text(exc))
        context = {
            "query": parse_pg_user_query(request.query_params, staff),
            "groups": groups,
            "admins": admins,
        }
        return render(request, "_pg_user_filter_body.html", context)
