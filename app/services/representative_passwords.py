"""Password changes of representatives and sub-representatives: web login and PasarGuard admin together."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import OrgPrincipal, OrgPrincipalWebIdentity, ResellerProfile
from app.services.credential_policy import validate_password_strength
from app.services.org_principals import get_principal
from app.services.pasarguard import PasarGuardError
from app.services.pg_panel_access import pg_password_follows_web
from app.services.principal_web_identity import get_web_identity
from app.services.redact import user_safe_error
from app.services.secret_box import encrypt_secret
from app.services.web_auth import hash_password, verify_password_hash

logger = logging.getLogger(__name__)

WRONG_CREDENTIALS = "یوزر یا رمز قدیم اشتباه است"
ENCRYPT_FAILED = "رمز‌گذاری رمز پاسارگارد ناموفق بود — دوباره تلاش کنید"
_FORBIDDEN = 403


async def set_own_admin_password(own_client: Any, pg_username: str, password: str) -> None:
    """Change one panel admin's password through its own login, or the owner's when its role may not.

    PasarGuard lets an admin edit itself only with ``admins.update``, a right that also reaches
    other admins and that a safe representative role therefore does not have. The caller has
    already checked who is asking, and ``pg_username`` comes from the stored record.
    """
    try:
        await own_client.modify_admin(pg_username, {"password": password})
    except PasarGuardError as exc:
        if exc.status_code != _FORBIDDEN:
            raise
        # Looked up at call time so a replaced client is used.
        from app.services.pasarguard import get_pg

        await get_pg().modify_admin(pg_username, {"password": password})


async def _change_panel_password(session: AsyncSession, principal: OrgPrincipal, password: str) -> None:
    from app.services.pasarguard import get_pg_for_principal, invalidate_pg_principal_cache  # heavy HTTP stack

    encrypted = encrypt_secret(password)
    if not encrypted:
        raise ValueError(ENCRYPT_FAILED)
    try:
        client = await get_pg_for_principal(session, principal_id=int(principal.id))
        await set_own_admin_password(client, str(principal.pg_username), password)
    except Exception as exc:
        logger.warning("principal password change failed principal=%s", principal.id, exc_info=True)
        raise ValueError(f"به‌روزرسانی رمز پاسارگارد ناموفق: {user_safe_error(exc)}") from exc
    principal.pg_password_enc = encrypted
    invalidate_pg_principal_cache(int(principal.id))


async def change_principal_password(
    session: AsyncSession,
    *,
    identity_id: int,
    old_username: str,
    current_password: str,
    new_password: str,
) -> OrgPrincipalWebIdentity:
    """Change the web password of a principal login and the password of its own panel admin. Commits.

    ``identity_id`` comes from the authenticated session. While panel access is closed only the web
    password changes: the panel password is a hidden random one then.
    """
    identity = await get_web_identity(session, int(identity_id))
    if (
        identity is None
        or old_username.strip().lower() != str(identity.web_username).lower()
        or not await asyncio.to_thread(verify_password_hash, current_password, identity.web_password_hash)
    ):
        raise ValueError(WRONG_CREDENTIALS)
    ok, error = validate_password_strength(new_password, username=identity.web_username)
    if not ok:
        raise ValueError(error)
    principal = await get_principal(session, int(identity.principal_id))
    if principal is None:
        raise ValueError(WRONG_CREDENTIALS)
    profile = (
        await session.get(ResellerProfile, int(principal.reseller_profile_id))
        if principal.reseller_profile_id
        else None
    )
    if (principal.pg_username or "").strip() and (profile is None or pg_password_follows_web(profile)):
        await _change_panel_password(session, principal, new_password)
    identity.web_password_hash = await asyncio.to_thread(hash_password, new_password)
    await session.commit()
    return identity
