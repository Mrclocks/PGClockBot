"""The «ابزار و پاکسازی» area: its list page, and the owner's «سلامت سیستم» page with its re-run buttons."""

from __future__ import annotations

from collections.abc import Callable

from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import pg_link_health
from app.services.pg_read_resilience import circuit_status
from app.services.state_cards import health_card, health_troubles
from app.services.stuck_work import RERUN_PATH, request_rerun, stuck_group
from app.services.system_health import collect_health
from app.services.tools_nav import HEALTH_HREF, TOOLS_LIST_HREF, tool_sections, tools_hub_sections


def register_tools_pages(
    app: FastAPI, *, render: Callable, require_staff: Callable, require_admin: Callable, get_db: Callable
) -> None:
    @app.get(TOOLS_LIST_HREF, response_class=HTMLResponse)
    async def tools_list(request: Request, staff: dict = Depends(require_staff)) -> HTMLResponse:
        # Same visibility as the sidebar: a tool shows only when its own route would admit this staff member.
        sections = tool_sections(staff)
        if not sections:
            raise HTTPException(status_code=403, detail="دسترسی به ابزار و پاکسازی ندارید")
        return render(request, "tools.html", {"staff": staff, "tool_sections": sections, "hub": tools_hub_sections(sections)})

    @app.get(HEALTH_HREF, response_class=HTMLResponse)
    async def system_health_page(
        request: Request, staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db)
    ) -> HTMLResponse:
        health = await collect_health(
            session, peer=request.client.host if request.client else "",
            forwarded_for=request.headers.get("x-forwarded-for") or "",
        )
        groups = (*health, await stuck_group(session))
        return render(request, "system_health.html", {
            "staff": staff, "groups": groups, "card": health_card(groups),
            "first_trouble": next((item for item in health_troubles(groups) if item.href), None),
            "pg_link_health": await pg_link_health.load_persisted_snapshot(session, circuit_status()),
        })

    @app.post(RERUN_PATH + "/{key}")
    async def system_health_rerun(
        key: str, staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db)
    ) -> RedirectResponse:
        try:
            kind = await request_rerun(session, staff, key)
        except ValueError as exc:
            return RedirectResponse(f"{HEALTH_HREF}?err={quote(str(exc))}", status_code=303)
        done = f"«{kind.label}» همین حالا دوباره اجرا می‌شود؛ چند ثانیهٔ دیگر صفحه را تازه کنید"
        return RedirectResponse(f"{HEALTH_HREF}?ok={quote(done)}", status_code=303)
