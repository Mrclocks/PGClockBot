"""Owner controls for a shop's «دسترسی به پاسارگارد» switch on the reseller edit page."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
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
    AccessChange,
    close_access_warning,
    close_pg_login,
    finish_pg_password_rotation,
    may_share_pg_credentials,
    open_pg_login,
    open_pg_panel_access,
    pg_panel_allowed,
    set_pg_panel_access,
)
from app.services.representative_access import close_logins_below

ROTATION_RETRY_PATH = "/resellers/{user_id}/pg-password-rotation"
# Hidden marker: an unchecked switch is not posted, so its absence alone must not close access.
ACCESS_SHOWN_FIELD = "pg_access_shown"
LOGIN_SHOWN_FIELD = "pg_login_shown"
ROTATION_DONE_MESSAGE = "رمز ادمین پاسارگارد عوض شد"


@dataclass(frozen=True, slots=True)
class AccessTarget:
    """What the owner chose: the PasarGuard pages of this panel, and signing in to PasarGuard itself."""

    pages: bool
    login: bool


def access_target_from_form(form: Mapping[str, Any], profile: ResellerProfile) -> AccessTarget:
    """The chosen state; a switch that was not on the form keeps its current one."""
    return AccessTarget(
        pages=bool(form.get("allow_pg_panel_access")) if form.get(ACCESS_SHOWN_FIELD) else pg_panel_allowed(profile),
        login=bool(form.get("pg_login_allowed")) if form.get(LOGIN_SHOWN_FIELD) else profile.pg_login_allowed is not False,
    )


def apply_access_before_save(profile: ResellerProfile, *, target: AccessTarget, share_panel_url: bool) -> None:
    """Open what was turned on inside the edit transaction, so a new password in the same save syncs."""
    if target.pages and not pg_panel_allowed(profile):
        open_pg_panel_access(profile)
    if target.login and profile.pg_login_allowed is False:
        open_pg_login(profile)
    profile.share_pg_panel_url = may_share_pg_credentials(
        allow_access=target.pages and target.login, share_panel_url=share_panel_url
    )


async def apply_access_after_save(
    session: AsyncSession, profile: ResellerProfile, *, target: AccessTarget
) -> str | None:
    """Close what was turned off after the edit is committed; returns a warning for the owner, if any."""
    closed: AccessChange | None = None
    if not target.login and profile.pg_login_allowed is not False:
        closed = await close_pg_login(session, profile)
    if not target.pages and pg_panel_allowed(profile):
        pages = await set_pg_panel_access(session, profile, False)
        closed = closed if closed is not None and closed.changed else pages
    if closed is None:
        return None
    # The sub-representatives' own logins close with it; what is not confirmed is repeated by the scheduler.
    await close_logins_below(session, int(profile.user_id))
    return await close_access_warning(session, profile, closed)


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
