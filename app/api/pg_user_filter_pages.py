"""The filter form of the PasarGuard users page, loaded when opened so the list itself reads nothing more."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.pg_route_support import PANEL_FAILURES, fragment_error, panel_error_text
from app.services.pg_read import PgReadDenied, staff_pg_read_client
from app.services.pg_user_filters import filter_admin_names, filter_groups
from app.services.pg_user_list import parse_pg_user_query


def register_pg_user_filter_pages(app: FastAPI, *, render: Callable, require_pg_perm: Callable, get_db: Callable) -> None:
    @app.get("/pg/users/filter", response_class=HTMLResponse)
    async def pg_user_filter_form(
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_users")),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        try:
            client = await staff_pg_read_client(session, staff)
            groups, admins = await asyncio.gather(filter_groups(client, staff), filter_admin_names(client, staff))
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
