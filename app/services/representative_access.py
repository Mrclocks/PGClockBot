"""Logins of sub-representatives: closed with the sub-representative or its parent, and renewed on request.

A sub-representative has its own PasarGuard admin, so turning it off here alone would leave that
login open. Closing replaces the panel password with a hidden one (``pg_panel_access``); its
customers keep their service. A login that was open before comes back with the next new password;
one the owner never opened stays closed.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import OrgPrincipal, OrgPrincipalWebIdentity, ResellerProfile
from app.services.credential_policy import generate_compliant_password
from app.services.org_principals import DEPTH_TWO, STATUS_ACTIVE
from app.services.pg_panel_access import (
    RotationOutcome,
    finish_pg_password_rotation,
    open_pg_login,
    pause_pg_login,
    pg_login_open,
    pg_panel_allowed,
)
from app.services.secret_box import encrypt_secret
from app.services.web_auth import hash_password

logger = logging.getLogger(__name__)

BATCH = 50

NO_LOGIN = "ورود این نماینده پیدا نشد"
TURNED_OFF = "این نماینده غیرفعال است؛ اول آن را فعال کنید"
NOT_CONFIRMED = "پاسارگارد پاسخ نداد؛ رمز تازه هنوز فعال نشده است. کمی بعد دوباره «رمز تازه» را بزنید"
ENCRYPT_FAILED = "ذخیرهٔ امن رمز ناموفق بود؛ دوباره تلاش کنید"


async def _profile_of(session: AsyncSession, principal_id: int) -> tuple[OrgPrincipal, ResellerProfile]:
    principal = await session.get(OrgPrincipal, int(principal_id))
    profile = await session.get(ResellerProfile, int(principal.reseller_profile_id or 0)) if principal else None
    if principal is None or profile is None or int(principal.depth) != DEPTH_TWO:
        raise ValueError(NO_LOGIN)
    return principal, profile


async def _may_have_panel_login(session: AsyncSession, principal: OrgPrincipal, profile: ResellerProfile) -> bool:
    """Open now, or only closed together with the shop or a parent that may log in again."""
    if pg_login_open(profile):
        return True
    allowed = pg_panel_allowed(profile) and profile.pg_login_allowed is not False
    return allowed and await _parent_login_is_open(session, principal)


async def _parent_login_is_open(session: AsyncSession, principal: OrgPrincipal) -> bool:
    parent = await session.get(OrgPrincipal, int(principal.parent_id or 0))
    above = await session.get(ResellerProfile, int(parent.reseller_profile_id or 0)) if parent is not None else None
    return pg_login_open(above)


async def _identity_of(session: AsyncSession, principal_id: int) -> OrgPrincipalWebIdentity | None:
    return await session.scalar(
        select(OrgPrincipalWebIdentity).where(OrgPrincipalWebIdentity.principal_id == int(principal_id))
    )


async def _renew_panel_password(session: AsyncSession, profile: ResellerProfile, password: str) -> None:
    secret = encrypt_secret(password)
    if not secret:
        raise ValueError(ENCRYPT_FAILED)
    if not pg_login_open(profile):
        open_pg_login(profile)
    profile.pg_password_rotation_enc = secret
    await session.commit()
    if await finish_pg_password_rotation(session, profile) == RotationOutcome.PENDING:
        raise ValueError(NOT_CONFIRMED)


async def renew_password(session: AsyncSession, principal_id: int) -> tuple[str, str]:
    """Give an active sub-representative a new web password, also for PasarGuard if it may log in there; commits.

    Returns the username and the password, which is not shown again. The caller authorizes.
    """
    principal, profile = await _profile_of(session, principal_id)
    identity = await _identity_of(session, principal_id)
    if identity is None:
        raise ValueError(NO_LOGIN)
    if str(principal.status) != STATUS_ACTIVE or not profile.is_active:
        raise ValueError(TURNED_OFF)
    username, password = str(identity.web_username), generate_compliant_password()
    if await _may_have_panel_login(session, principal, profile):
        await _renew_panel_password(session, profile, password)
    identity.web_password_hash = await asyncio.to_thread(hash_password, password)
    await session.commit()
    return username, password


def _open_logins(child: Any, parent: Any) -> Any:
    """Sub-representatives with an open panel login; the ones from before shares existed are left alone."""
    return (
        select(ResellerProfile.id)
        .join(child, child.reseller_profile_id == ResellerProfile.id)
        .join(parent, parent.id == child.parent_id)
        .where(
            child.depth == DEPTH_TWO,
            ResellerProfile.shares_parent_package.is_(True),
            ResellerProfile.allow_pg_panel_access.is_not(False),
            ResellerProfile.pg_login_allowed.is_not(False),
            ResellerProfile.panel_login_paused.is_(False),
        )
        .order_by(ResellerProfile.id)
        .limit(BATCH)
    )


async def _close(session: AsyncSession, profile_ids: list[int]) -> bool:
    """Close these panel logins; False when PasarGuard did not confirm one yet (the scheduler repeats it)."""
    confirmed = True
    for profile_id in profile_ids:
        profile = await session.get(ResellerProfile, profile_id)
        if profile is not None:
            confirmed = await pause_pg_login(session, profile) != RotationOutcome.PENDING and confirmed
    return confirmed


async def close_login(session: AsyncSession, principal_id: int) -> bool:
    """Close the panel login of a sub-representative that was just turned off; the caller authorized it."""
    principal = await session.get(OrgPrincipal, int(principal_id))
    return await _close(session, [int(principal.reseller_profile_id)] if principal and principal.reseller_profile_id else [])


async def close_logins_below(session: AsyncSession, parent_shop_id: int) -> bool:
    """Close the logins below a representative whose own was just closed; the caller has committed that."""
    parent, owner = aliased(OrgPrincipal), aliased(ResellerProfile)
    query = _open_logins(aliased(OrgPrincipal), parent)
    below = query.join(owner, owner.id == parent.reseller_profile_id).where(owner.user_id == int(parent_shop_id))
    confirmed, last_id = True, 0
    while ids := [int(i) for i in await session.scalars(below.where(ResellerProfile.id > last_id))]:
        confirmed = await _close(session, ids) and confirmed
        last_id = ids[-1]
    return confirmed


async def settle_logins(session_factory: Callable[[], Any]) -> int:
    """Scheduler pass: close logins below a turned-off account, and finish password changes left unconfirmed."""
    child, parent = aliased(OrgPrincipal), aliased(OrgPrincipal)
    query = _open_logins(child, parent).where(or_(child.status != STATUS_ACTIVE, parent.status != STATUS_ACTIVE))
    async with session_factory() as session:
        closing = [int(i) for i in (await session.scalars(query)).all()]
        waiting = [int(i) for i in (await session.scalars(
            select(ResellerProfile.id)
            .where(and_(ResellerProfile.pg_password_rotation_enc.is_not(None), ResellerProfile.pg_admin_username.is_not(None)))
            .order_by(ResellerProfile.id).limit(BATCH)
        )).all()]
    for profile_id in dict.fromkeys([*closing, *waiting]):
        async with session_factory() as session:
            try:
                if profile_id in closing:
                    await _close(session, [profile_id])
                elif (profile := await session.get(ResellerProfile, profile_id)) is not None:
                    await finish_pg_password_rotation(session, profile)
            except Exception:
                logger.exception("settling the panel login of profile=%s failed", profile_id)
    return len(closing) + len(waiting)
