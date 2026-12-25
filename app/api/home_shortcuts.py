"""Save the home page's shortcuts of the signed-in person; answers with the new tiles (home-shortcuts.js)."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.home_shortcuts import save_home_shortcuts

HOME_SHORTCUTS_PATH = "/home/shortcuts"


def register_home_shortcuts(app: FastAPI, *, require_staff: Callable, get_db: Callable, render: Callable) -> None:
    @app.post(HOME_SHORTCUTS_PATH, response_class=HTMLResponse)
    async def save_shortcuts(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        form = await request.form()
        try:
            shortcuts = await save_home_shortcuts(session, staff, form.getlist("shortcut"))
        except ValueError as exc:
            return HTMLResponse(str(exc), status_code=400, media_type="text/plain")
        return render(request, "_home_shortcut_tiles.html", {"staff": staff, "shortcuts": shortcuts})
