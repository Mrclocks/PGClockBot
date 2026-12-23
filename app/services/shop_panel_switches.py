"""The owner's two PasarGuard switches of a representative, saved the same way from the web and the bot.

``pages`` are the PasarGuard pages of this panel and bot; ``login`` is signing in to PasarGuard itself.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerProfile
from app.services.pg_panel_access import (
    AccessChange,
    close_access_warning,
    close_pg_login,
    may_share_pg_credentials,
    open_pg_login,
    open_pg_panel_access,
    pg_panel_allowed,
    set_pg_panel_access,
)
from app.services.representative_access import close_logins_below

Switch = Literal["pages", "login"]


@dataclass(frozen=True, slots=True)
class AccessTarget:
    """What the owner chose: the PasarGuard pages of this panel, and signing in to PasarGuard itself."""

    pages: bool
    login: bool


def current_access(profile: ResellerProfile) -> AccessTarget:
    return AccessTarget(pages=pg_panel_allowed(profile), login=profile.pg_login_allowed is not False)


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


async def set_panel_switch(
    session: AsyncSession, profile: ResellerProfile, switch: Switch, *, on: bool
) -> str | None:
    """Put one switch in the given state, safe to repeat; returns a warning for the owner, if any. Commits."""
    target = replace(current_access(profile), **{switch: on})
    apply_access_before_save(profile, target=target, share_panel_url=bool(profile.share_pg_panel_url))
    await session.commit()
    return await apply_access_after_save(session, profile, target=target)
