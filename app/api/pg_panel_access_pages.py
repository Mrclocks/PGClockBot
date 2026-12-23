"""Owner controls for a shop's «دسترسی به پاسارگارد» switch on the reseller edit page."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import quote

from fastapi import Depends, FastAPI
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerProfile
from app.services.pg_panel_access import (
    ROTATION_FAILED_MESSAGE,
    RotationOutcome,
    finish_pg_password_rotation,
    pg_panel_allowed,
)
from app.services.shop_panel_switches import AccessTarget

ROTATION_RETRY_PATH = "/resellers/{user_id}/pg-password-rotation"
# Hidden marker: an unchecked switch is not posted, so its absence alone must not close access.
ACCESS_SHOWN_FIELD = "pg_access_shown"
LOGIN_SHOWN_FIELD = "pg_login_shown"
ROTATION_DONE_MESSAGE = "رمز ادمین پاسارگارد عوض شد"


def access_target_from_form(form: Mapping[str, Any], profile: ResellerProfile) -> AccessTarget:
    """The chosen state; a switch that was not on the form keeps its current one."""
    return AccessTarget(
        pages=bool(form.get("allow_pg_panel_access")) if form.get(ACCESS_SHOWN_FIELD) else pg_panel_allowed(profile),
        login=bool(form.get("pg_login_allowed")) if form.get(LOGIN_SHOWN_FIELD) else profile.pg_login_allowed is not False,
    )


def _edit_redirect(user_id: int, *, ok: str = "", err: str = "") -> RedirectResponse:
    query = f"edit={int(user_id)}"
    if err:
        query += f"&err={quote(err)}"
    elif ok:
        query += f"&ok={quote(ok)}"
    return RedirectResponse(f"/resellers?{query}", status_code=303)


def register_pg_panel_access_pages(
    app: FastAPI, *, require_admin: Callable, get_db: Callable
) -> None:
    @app.post(ROTATION_RETRY_PATH)
    async def retry_pg_password_rotation(
        user_id: int,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        profile = (
            await session.execute(
                select(ResellerProfile).where(ResellerProfile.user_id == int(user_id))
            )
        ).scalar_one_or_none()
        if profile is None:
            return RedirectResponse("/resellers", status_code=303)
        outcome = await finish_pg_password_rotation(session, profile)
        if outcome == RotationOutcome.PENDING:
            return _edit_redirect(user_id, err=ROTATION_FAILED_MESSAGE)
        return _edit_redirect(user_id, ok=ROTATION_DONE_MESSAGE)
