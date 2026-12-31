"""The list pages of the panel's menu: «فروشگاه», «تنظیمات» and PasarGuard's «ساختار».

Each only links to pages the sidebar registry already offers the signed-in person, so a list never names a page
its route would refuse.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.finance_tabs import REPORTS_TAB, SETTINGS_VIEW
from app.services.identity_chrome import hierarchy_identity
from app.services.marketing_nav import marketing_store_sections, marketing_sections
from app.services.mobile_bar import DEFAULT_LOOK
from app.services.nav_areas import (
    PG_STRUCTURE_HREF,
    SETTINGS_LIST_HREF,
    STORE_HREF,
    PanelNav,
    panel_nav,
    pg_structure_sections,
    settings_sections,
    store_sections,
)
from app.services.nav_work_counts import NO_WORK
from app.services.platform_identity import is_explicit_owner_staff
from app.services.settings_hub import with_version
from app.services.representative_rights import staff_may_manage_children
from app.services.store_state import sells_to_resellers, store_values, with_values
from app.services.tools_nav import tool_sections
from app.services.updates import local_version, peek_update_cache


def _open_tab(request: Request) -> str:
    """The address's tab; a finance settings page is none of the finance tabs, whatever tab it will lead back to."""
    if request.url.path == "/finance":
        settings = request.query_params.get("settings")
        if settings == "export" or request.query_params.get("export"):
            return REPORTS_TAB  # The Excel export opens from «گزارش».
        if settings:
            return SETTINGS_VIEW
    return request.query_params.get("tab") or ""


def nav_for_request(request: Request, staff: dict[str, Any]) -> PanelNav:
    return panel_nav(
        staff,
        hierarchy_identity(staff),
        is_owner=bool(is_explicit_owner_staff(staff)),
        marketing_sections=marketing_sections(staff),
        tool_sections=tool_sections(staff),
        bar_order=getattr(request.state, "bar_look", DEFAULT_LOOK).order,
        path=request.url.path,
        tab=_open_tab(request),
        work=getattr(request.state, "panel_work_counts", NO_WORK),
    )


def register_nav_pages(app: FastAPI, *, render: Callable, require_staff: Callable, get_db: Callable) -> None:
    @app.get(STORE_HREF, response_class=HTMLResponse)
    async def store_list(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db)
    ) -> HTMLResponse:
        nav = nav_for_request(request, staff)
        hub = store_sections(
            nav.areas, marketing_store_sections(marketing_sections(staff)),
            reseller_plans=sells_to_resellers(staff), child_plans=staff_may_manage_children(staff),
        )
        if not hub:
            raise HTTPException(status_code=403, detail="دسترسی به فروشگاه ندارید")
        hub = with_values(hub, await store_values(session, staff))
        return render(request, "store.html", {"staff": staff, "nav": nav, "hub": hub})

    @app.get(SETTINGS_LIST_HREF, response_class=HTMLResponse)
    async def settings_list(request: Request, staff: dict = Depends(require_staff)) -> HTMLResponse:
        nav = nav_for_request(request, staff)
        hub = settings_sections(nav.areas, bar=nav.bar, is_owner=bool(is_explicit_owner_staff(staff)))
        # Only what the last check found: opening the list never waits for the network.
        hub = with_version(hub, local_version(), is_new=bool((peek_update_cache() or {}).get("update_available")))
        return render(request, "panel_settings.html", {"staff": staff, "nav": nav, "hub": hub})

    @app.get(PG_STRUCTURE_HREF, response_class=HTMLResponse)
    async def pg_structure(request: Request, staff: dict = Depends(require_staff)) -> HTMLResponse:
        nav = nav_for_request(request, staff)
        hub = pg_structure_sections(nav.sections)
        if not hub:
            raise HTTPException(status_code=403, detail="دسترسی به پاسارگارد ندارید")
        return render(request, "pg_structure.html", {"staff": staff, "nav": nav, "hub": hub})
