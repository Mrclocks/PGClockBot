"""The Mini App's staff member as the ``staff`` record the shared services check.

Lists, cards and money read only the database (``desk_staff``). Changing a VPN service also needs the live PasarGuard
rights of the account (``panel_staff``), which costs panel calls, so it is loaded only for those actions.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import OrgPrincipal, ResellerProfile
from app.services.bot_principal_identity import resolve_bot_org_principal, resolve_bot_principal_bridge
from app.services.miniapp_staff import NO_PERMISSION, MiniStaff, StaffDenied
from app.services.org_principals import attach_org_principal_fields
from app.services.org_scope import visible_principal_ids


def _label(who: MiniStaff) -> str:
    return (who.user.username or "").strip() or str(int(who.user.telegram_id or 0))


def _shop_profile(who: MiniStaff) -> ResellerProfile:
    if who.profile is None or not who.profile.is_active:
        raise StaffDenied(NO_PERMISSION)
    return who.profile


def _shop_identity(who: MiniStaff) -> dict[str, Any]:
    """Which shop bot the identity rules should answer for; the platform itself has none."""
    if who.shop_id is None:
        return {"is_reseller_bot": False}
    profile = _shop_profile(who)
    return {
        "is_reseller_bot": True, "reseller_profile_id": int(profile.id), "reseller_owner_id": int(profile.user_id),
    }


def _shop_record(who: MiniStaff) -> dict[str, Any]:
    profile = _shop_profile(who)
    return {
        "role": "reseller", "web_owner": False, "username": _label(who), "bot_user_id": int(profile.user_id),
        "reseller_profile_id": int(profile.id), "permissions": sorted(who.authz.shop_permissions),
        "pg_admin_username": profile.pg_admin_username or None,
    }


async def _principal(session: AsyncSession, who: MiniStaff) -> OrgPrincipal:
    if who.shop_id is None and not who.is_admin:
        raise StaffDenied(NO_PERMISSION)
    principal = await resolve_bot_org_principal(session, db_user=who.user, **_shop_identity(who))
    if principal is None:
        raise StaffDenied(NO_PERMISSION)
    return principal


async def desk_staff(session: AsyncSession, who: MiniStaff) -> dict[str, Any]:
    """The caller for everything that does not touch the VPN panel; ``StaffDenied`` when they hold no office."""
    principal = await _principal(session, who)
    if who.shop_id is None:
        record: dict[str, Any] = {
            "role": "admin", "web_owner": True, "username": _label(who), "bot_user_id": int(who.user.id),
        }
    else:
        record = _shop_record(who)
    return attach_org_principal_fields(
        record, principal, visible_principal_ids=await visible_principal_ids(session, principal)
    )


async def panel_staff(session: AsyncSession, who: MiniStaff) -> dict[str, Any]:
    """The caller with the live PasarGuard rights, for anything that changes a VPN service."""
    if who.shop_id is None and not who.is_admin:
        raise StaffDenied(NO_PERMISSION)
    resolution = await resolve_bot_principal_bridge(session, db_user=who.user, **_shop_identity(who))
    if resolution is None:
        raise StaffDenied(NO_PERMISSION)
    return {**resolution.staff, "username": _label(who)}
