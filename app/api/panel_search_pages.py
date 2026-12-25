"""JSON search over customers, panel pages and settings for the panel's search box."""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache

from fastapi import Depends, FastAPI, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.status_render import templates
from app.services.identity_chrome import hierarchy_identity
from app.services.marketing_nav import marketing_sections
from app.services.panel_nav import NavViewer, viewer_from_context
from app.services.panel_search import (
    PanelSearchHit,
    can_search_customers,
    customer_hits,
    grouped_hits,
    panel_search,
)
from app.services.platform_identity import is_explicit_owner_staff
from app.services.settings_search import SEARCH_QUERY_MAX_LEN
from app.services.shop_scope import ShopScopeError, resolve_shop_scope_id
from app.services.tools_nav import tool_sections

SEARCH_PATH = "/panel-search"


@lru_cache(maxsize=256)
def _tile(icon: str) -> str:
    """The coloured square of an icon, as every list of the panel draws it."""
    return str(templates.env.get_template("_icons.html").module.icon_tile(icon))


def _row(hit: PanelSearchHit) -> dict[str, str]:
    return {"label": hit.label, "where": hit.where, "href": hit.href, "group": hit.group, "tile": _tile(hit.icon)}


def _viewer(staff: dict) -> NavViewer:
    return viewer_from_context(
        staff,
        hierarchy_identity(staff),
        is_owner=is_explicit_owner_staff(staff),
        marketing_sections=marketing_sections(staff),
        tool_sections=tool_sections(staff),
    )


async def _customers(session: AsyncSession, viewer: NavViewer, staff: dict, query: str) -> list[PanelSearchHit]:
    """Customers of the shop the signed-in person works for; none for someone without a customers list or a shop."""
    if not can_search_customers(viewer):
        return []
    try:
        shop_id = resolve_shop_scope_id(staff)
    except ShopScopeError:
        return []
    return await customer_hits(session, query, shop_id=shop_id)


def register_panel_search_pages(app: FastAPI, *, require_staff: Callable, get_db: Callable) -> None:
    @app.get(SEARCH_PATH)
    async def panel_search_json(
        q: str = Query("", max_length=SEARCH_QUERY_MAX_LEN),
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> JSONResponse:
        viewer = _viewer(staff)
        groups = grouped_hits([*await _customers(session, viewer, staff, q), *panel_search(viewer, q)])
        return JSONResponse(
            {"results": [_row(hit) for group in groups for hit in group.hits]},
            headers={"Cache-Control": "no-store"},
        )
