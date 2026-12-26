"""Make a representative's panel admin again after a restore brought back a shop the panel no longer has.

Same name, same stored password, the recorded package and role; the shop's customers go back to it.
Their volume, usage and links do not change. The panel adds a customer's usage to a new owner only when
someone owned them before, so whatever it did not count is taken off the new admin's limit: what was
used stays used until the next renewal. A shop that was off comes back off.

A stopped run is repeated from the start: every step writes the same values again.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import OrgPrincipal, ResellerPlan, ResellerProfile, UserService
from app.services.account_hold_guard import open_shop_hold_id
from app.services.billing import GB
from app.services.credential_policy import generate_compliant_password
from app.services.hand_added import NONE_ADDED, LiveLimits, limits_with
from app.services.panel_ownership import give_users, users_on_panel
from app.services.pasarguard import invalidate_pg_principal_cache, invalidate_pg_reseller_cache
from app.services.pg_admin_roles import AdminRoleError, apply_admin_role, resolve_new_admin_role_id
from app.services.pg_admin_subscription import STATUS_EXPIRED, get_subscription
from app.services.pg_read_cache import uncached_reads
from app.services.representative_group_roles import plan_role_id
from app.services.representative_limits import confirm_limits, limits_payload
from app.services.representative_role import default_role_id
from app.services.representative_shares import shares_passed_on, total_of
from app.services.secret_box import decrypt_secret, encrypt_secret
from app.services.volume_count import forget_recent_count

logger = logging.getLogger(__name__)

PASSWORD_LENGTH = 24
# A limit of 0 would mean «unlimited».
SMALLEST_LIMIT = int(GB)
NO_SHOP = "این نماینده در ربات پیدا نشد"
STILL_MISSING = "پنل حساب ساخته‌شده را نشان نداد؛ کمی بعد دوباره بزنید."


async def _shop(session: AsyncSession, pg_username: str) -> tuple[ResellerProfile, OrgPrincipal | None]:
    profile = await session.scalar(
        select(ResellerProfile).where(ResellerProfile.pg_admin_username == pg_username).order_by(ResellerProfile.id).limit(1)
    )
    if profile is None:
        raise ValueError(NO_SHOP)
    principal = await session.scalar(
        select(OrgPrincipal).where(OrgPrincipal.reseller_profile_id == profile.id).order_by(OrgPrincipal.id).limit(1)
    )
    return profile, principal


async def _password(session: AsyncSession, profile: ResellerProfile, principal: OrgPrincipal | None) -> str:
    """The stored panel password; a new one, saved first, when none can be read. The old API key died with the admin."""
    holders = [row for row in (profile, principal) if row is not None]
    stored = decrypt_secret(profile.pg_admin_password_enc) or decrypt_secret(principal.pg_password_enc if principal else None)
    password = stored or generate_compliant_password(PASSWORD_LENGTH)
    sealed = None if stored else encrypt_secret(password)
    for row in holders:
        row.pg_api_key_enc = None
    if sealed:
        profile.pg_admin_password_enc = sealed
        if principal is not None:
            principal.pg_password_enc = sealed
    await session.commit()
    return password


async def _role_id(session: AsyncSession, pg: Any, profile: ResellerProfile) -> int | None:
    try:
        return await resolve_new_admin_role_id(pg, profile.pg_role_id or None)
    except AdminRoleError:
        logger.info("the stored panel role of shop %s is gone; taking the default one", profile.user_id)
    plan = await session.get(ResellerPlan, profile.plan_id) if profile.plan_id else None
    return await resolve_new_admin_role_id(pg, await plan_role_id(pg, plan, await default_role_id(pg)))


async def _limits(session: AsyncSession, pg_username: str) -> tuple[LiveLimits, int]:
    sub = await get_subscription(session, pg_username)
    limits = limits_with(total_of(sub), await shares_passed_on(session, pg_username), NONE_ADDED)
    return limits, int(sub.limits_version or 0) if sub is not None else 0


async def _is_off(session: AsyncSession, profile: ResellerProfile, pg_username: str) -> bool:
    """Whether its period, its balance or the owner had stopped this shop; the jobs cut its customers again."""
    is_off = await open_shop_hold_id(session, pg_username) is not None
    sub = await get_subscription(session, pg_username)
    if sub is not None and sub.access_status == STATUS_EXPIRED:
        sub.expired_at, sub.access_pending, is_off = sub.expired_at or datetime.now(timezone.utc), True, True
    if profile.billing_suspended_at is not None:
        profile.billing_access_pending = is_off = True
    return is_off


async def _customers(session: AsyncSession, shop_id: int) -> dict[int, str]:
    rows = await session.execute(
        select(UserService.pg_user_id, UserService.pg_username).where(
            UserService.shop_id == shop_id, UserService.pg_user_id.is_not(None), UserService.panel_missing_at.is_(None),
        )
    )
    return {int(user_id): str(name or "").strip().lower() for user_id, name in rows}


async def _admin(pg: Any, pg_username: str) -> dict[str, Any]:
    with uncached_reads():
        admin = await pg.get_admin(pg_username)
    if not isinstance(admin, dict) or not admin:
        raise ValueError(STILL_MISSING)
    return admin


async def rebuild_representative(session: AsyncSession, pg: Any, pg_username: str) -> int:
    """Create the admin unless it is there and return its customers; the number of customers returned."""
    profile, principal = await _shop(session, pg_username)
    shop_id, principal_id = int(profile.user_id), int(principal.id) if principal is not None else None
    limits, version = await _limits(session, pg_username)
    gate, _found = await pg.get_admin_gate(pg_username)
    if gate == "missing":
        payload = {
            "username": pg_username, "password": await _password(session, profile, principal),
            "note": f"PGClockBot reseller #{shop_id}", **limits_payload(limits.volume_bytes, limits.users, {}),
        }
        role_id = await _role_id(session, pg, profile)
        apply_admin_role(payload, role_id)
        profile.pg_role_id = role_id
        await session.commit()
        await pg.create_admin(payload)
    await _admin(pg, pg_username)
    invalidate_pg_reseller_cache(shop_id)
    invalidate_pg_principal_cache(principal_id)
    with uncached_reads():
        users = await users_on_panel(pg, await _customers(session, shop_id))
    await give_users(pg, [int(user["id"]) for user in users], pg_username)
    if await _is_off(session, profile, pg_username):
        await pg.modify_admin(pg_username, {"status": "disabled"})
    if limits.volume_bytes:
        used = sum(int(user.get("used_traffic") or 0) for user in users)
        uncounted = max(0, used - int((await _admin(pg, pg_username)).get("used_traffic") or 0))
        await pg.modify_admin(pg_username, {"data_limit": max(SMALLEST_LIMIT, limits.volume_bytes - uncounted)})
    await confirm_limits(session, pg_username, version)
    await forget_recent_count(session, [pg_username])
    await session.commit()
    logger.warning("representative of shop %s rebuilt on the panel with %s customers", shop_id, len(users))
    return len(users)
