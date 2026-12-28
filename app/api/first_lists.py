"""The first answer of the lists that settings tabs draw in the browser, sent with the page so it is shown once."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import entry_approval, service_import_requests
from app.services.service_import_admin import import_scope, recent_attempts

IMPORT_REQUESTS_PERM = "service_import"


async def first_lists(session: AsyncSession, staff: dict, tab: str) -> dict[str, Any]:
    """The template values of ``tab``; a list this staff member may not read is left out, so its card stays hidden."""
    if tab == "limits":
        return await _entry_requests(session, staff)
    if tab == "service_import":
        return await _import_lists(session, staff)
    return {}


async def _entry_requests(session: AsyncSession, staff: dict) -> dict[str, Any]:
    try:
        shop_key = entry_approval.approval_scope(staff)
    except PermissionError:
        return {}
    view = entry_approval.VIEW_PENDING
    rows = await entry_approval.list_requests(session, shop_key, view=view)
    return {"first_entry_requests": {"view": view, "requests": rows}}


async def _import_lists(session: AsyncSession, staff: dict) -> dict[str, Any]:
    lists: dict[str, Any] = {}
    try:
        scope = import_scope(staff)
        lists["first_import_attempts"] = await recent_attempts(session, scope)
        lists["import_is_platform"] = scope is None
        scope = import_scope(staff, IMPORT_REQUESTS_PERM)
        lists["first_import_requests"] = await service_import_requests.list_requests(session, scope)
    except PermissionError:
        return lists
    return lists
