"""Steps every PasarGuard gate of the bot shares: tamper check, identity, live capabilities, reading ids and lists.

The gates for users, templates and groups, and hosts and nodes add their own actions and messages on top.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser
from app.services.bot_principal_identity import (
    BotPrincipalResolution,
    callback_carries_principal_tamper,
    resolve_bot_pg_family_identity,
)
from app.services.principal_pg_authz import (
    apply_level1_pg_local_safety,
    is_level1_principal_staff,
    principal_pg_authz_ready,
)

TAMPER_NEEDLES = (
    "pg_username", "pg_admin", "parent_id", "org_scope", "org_visible", "web_owner", "org_depth", "org_principal",
    "org_parent", "principal_id", "depth=",
)


def callback_carries_identity_tamper(callback_data: str | None) -> bool:
    """True when callback tries to inject principal / PG identity fields."""
    if callback_carries_principal_tamper(callback_data):
        return True
    lowered = str(callback_data or "").lower()
    return any(needle in lowered for needle in TAMPER_NEEDLES)


def prepare_staff(resolution: BotPrincipalResolution) -> dict[str, Any] | None:
    """The staff with its live PasarGuard capabilities, or None when they are not known."""
    staff = dict(resolution.staff)
    if is_level1_principal_staff(staff):
        staff = apply_level1_pg_local_safety(staff)
    return staff if principal_pg_authz_ready(staff) else None


async def resolve_identity(
    session: AsyncSession | None,
    *,
    db_user: BotUser | None,
    is_reseller_bot: bool,
    reseller_profile_id: int | None,
    reseller_owner_id: int | None,
    callback_data: str | None,
) -> BotPrincipalResolution | str:
    """Who is acting, or the reason to refuse."""
    if session is None or db_user is None:
        return "unauthenticated"
    return await resolve_bot_pg_family_identity(
        session,
        db_user=db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_profile_id=reseller_profile_id,
        reseller_owner_id=reseller_owner_id,
        identity_tamper=callback_carries_identity_tamper(callback_data),
    )


def id_of(obj: Mapping[str, Any] | None) -> int:
    if not isinstance(obj, Mapping):
        return 0
    try:
        return int(obj.get("id") or 0)
    except (TypeError, ValueError):
        return 0


def unwrap_list(raw: Any, kind: str) -> list[dict[str, Any]]:
    """The rows of a PasarGuard list, sent bare or under the name of its kind."""
    if isinstance(raw, dict):
        raw = next((raw[key] for key in (kind, "items", "data") if isinstance(raw.get(key), list)), None)
    return [row for row in raw if isinstance(row, dict)] if isinstance(raw, list) else []
