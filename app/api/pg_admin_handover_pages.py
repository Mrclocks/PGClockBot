"""«حذف و انتقال کاربران» of a plain PasarGuard admin (platform account only; loaded when opened)."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import pg_page_common
from app.api.pg_route_support import PANEL_FAILURES, back_to, fragment_error, panel_error_text
from app.services.action_reasons import REASON_MAX, log_reasoned_action, reason_from_form
from app.services.numbers import to_fa_digits
from app.services.pg_admin_handover import BAD_TARGET, delete_admin_moving_users, handover_reason, load_handover

ADMINS_PATH = "/pg/admins"


def _target_id(raw: object) -> int:
    text = str(raw or "")
    if not (text.isascii() and text.isdigit() and len(text) <= 10):
        raise ValueError(BAD_TARGET)
    return int(text)


def register_pg_admin_handover_pages(
    app: FastAPI, *, render: Callable, require_pg_perm: Callable, get_db: Callable
) -> None:
    require_admins_page = require_pg_perm("pg_admins")

    @app.get("/pg/admins/{username}/handover", response_class=HTMLResponse)
    async def pg_admin_handover_form(
        username: str,
        request: Request,
        staff: dict = Depends(require_admins_page),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        try:
            handover = await load_handover(session, pg_page_common.get_pg(), staff, username)
        except PANEL_FAILURES as exc:
            return fragment_error(panel_error_text(exc))
        return render(request, "_pg_admin_handover_body.html", {"handover": handover})

    @app.post("/pg/admins/{username}/handover")
    async def pg_admin_handover_save(
        username: str,
        request: Request,
        staff: dict = Depends(require_admins_page),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        form = await request.form()
        try:
            reason, target_id = reason_from_form(form), _target_id(form.get("target_id"))
            handover, target = await delete_admin_moving_users(
                session, pg_page_common.get_pg(), staff, username, target_id
            )
        except PANEL_FAILURES as exc:
            return back_to(ADMINS_PATH, err=panel_error_text(exc))
        await log_reasoned_action(
            session, staff, action="pg_admin_delete", target_type="pg_admin", target_id=None,
            reason=handover_reason(handover, target, reason)[:REASON_MAX],
        )
        moved = to_fa_digits(handover.user_count)
        return back_to(ADMINS_PATH, ok=f"ادمین «{handover.username}» حذف شد و {moved} کاربرش به «{target.username}» رسید")
