"""Logins of sub-representatives: closed with the sub-representative or its parent, and renewed on request.

A sub-representative has its own PasarGuard admin, so turning it off here alone would leave that
login open. Closing replaces the panel password with a hidden one (``pg_panel_access``); its
customers keep their service, and a new password is given when it may log in again.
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
    open_pg_panel_access,
    pg_panel_allowed,
    set_pg_panel_access,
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


async def _parent_login_is_open(session: AsyncSession, principal: OrgPrincipal) -> bool:
    parent = await session.get(OrgPrincipal, int(principal.parent_id or 0))
    above = await session.get(ResellerProfile, int(parent.reseller_profile_id or 0)) if parent is not None else None
    return pg_panel_allowed(above)


async def _identity_of(session: AsyncSession, principal_id: int) -> OrgPrincipalWebIdentity | None:
    return await session.scalar(
        select(OrgPrincipalWebIdentity).where(OrgPrincipalWebIdentity.principal_id == int(principal_id))
    )


async def _renew_panel_password(session: AsyncSession, profile: ResellerProfile, password: str) -> None:
    secret = encrypt_secret(password)
    if not secret:
        raise ValueError(ENCRYPT_FAILED)
    if not pg_panel_allowed(profile):
        open_pg_panel_access(profile)
    profile.pg_password_rotation_enc = secret
    await session.commit()
    if await finish_pg_password_rotation(session, profile) == RotationOutcome.PENDING:
        raise ValueError(NOT_CONFIRMED)


async def renew_password(session: AsyncSession, principal_id: int) -> tuple[str, str]:
    """Give an active sub-representative one new password for the web panel and PasarGuard; commits.

    Returns the username and the password, which is not shown again. The caller authorizes. While the
    parent's own PasarGuard access is closed, only the web password changes.
    """
    principal, profile = await _profile_of(session, principal_id)
    identity = await _identity_of(session, principal_id)
    if identity is None:
        raise ValueError(NO_LOGIN)
    if str(principal.status) != STATUS_ACTIVE or not profile.is_active:
        raise ValueError(TURNED_OFF)
    username, password = str(identity.web_username), generate_compliant_password()
    if await _parent_login_is_open(session, principal):
        await _renew_panel_password(session, profile, password)
    identity.web_password_hash = await asyncio.to_thread(hash_password, password)
    await session.commit()
    return username, password


def _login_must_close() -> tuple[Any, Any]:
    """Sub-representatives with an open panel login that are turned off, or below a parent without one."""
    child, parent, above = aliased(OrgPrincipal), aliased(OrgPrincipal), aliased(ResellerProfile)
    query = (
        select(ResellerProfile.id)
        .join(child, child.reseller_profile_id == ResellerProfile.id)
        .join(parent, parent.id == child.parent_id)
        .outerjoin(above, above.id == parent.reseller_profile_id)
        .where(
            child.depth == DEPTH_TWO,
            or_(ResellerProfile.allow_pg_panel_access.is_(None), ResellerProfile.allow_pg_panel_access.is_(True)),
            or_(child.status != STATUS_ACTIVE, parent.status != STATUS_ACTIVE, above.allow_pg_panel_access.is_(False)),
        )
        .order_by(ResellerProfile.id)
        .limit(BATCH)
    )
    return query, parent


async def _close(session: AsyncSession, profile_ids: list[int]) -> bool:
    """Close these panel logins; False when PasarGuard did not confirm one yet (the scheduler repeats it)."""
    confirmed = True
    for profile_id in profile_ids:
        profile = await session.get(ResellerProfile, profile_id)
        if profile is not None:
            change = await set_pg_panel_access(session, profile, False)
            confirmed = confirmed and change.rotation != RotationOutcome.PENDING
    return confirmed


async def close_login(session: AsyncSession, principal_id: int) -> bool:
    """Close the panel login of a sub-representative that was just turned off; the caller authorized it."""
    principal = await session.get(OrgPrincipal, int(principal_id))
    return await _close(session, [int(principal.reseller_profile_id)] if principal and principal.reseller_profile_id else [])


async def close_logins_below(session: AsyncSession, parent_shop_id: int) -> bool:
    """Close at once what must be closed below one representative; the caller has committed its change."""
    query, parent = _login_must_close()
    owner = aliased(ResellerProfile)
    ids = (await session.scalars(
        query.join(owner, owner.id == parent.reseller_profile_id).where(owner.user_id == int(parent_shop_id))
    )).all()
    return await _close(session, [int(i) for i in ids])


async def settle_logins(session_factory: Callable[[], Any]) -> int:
    """Scheduler pass: close logins that must be closed, and finish password changes left unconfirmed."""
    query, _parent = _login_must_close()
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
