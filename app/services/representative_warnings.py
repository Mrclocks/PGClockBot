"""What the owner must look at: representatives with a risky PasarGuard role, and sub-representatives without a volume.

A risky role is made safe in place when only representatives have it. A role that other admins use
too is left alone; its representatives move to a safe copy with the same limits, groups and templates.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgAdminSubscription, ResellerPlan, ResellerProfile
from app.services.billing import BILLING_MODE_PAYG
from app.services.pg_access import clear_platform_pg_capability_cache
from app.services.pg_role_admin import BUILT_IN_ROLE_IDS, RoleRefused, assert_live_owner, load_editable_role
from app.services.pg_role_safety import SAFE_ROLE_NAME, role_risks, safe_role, safe_role_change
from app.services.representative_parent_state import children_query

logger = logging.getLogger(__name__)

LIMIT = 100
# Everything of a role that a safe copy keeps; permissions are made safe first.
_COPIED = ("permissions", "limits", "features", "access", "hwid", "disabled_when_limited", "disconnect_users_when_disabled")
_COPIES = 20

ALREADY_SAFE = "این نقش همین حالا امن است"
NOBODY = "نماینده‌ای این نقش را ندارد"
NO_NAME = "نامی برای نقش تازه پیدا نشد؛ یکی از نقش‌های قدیمی «نماینده» را حذف کنید"


@dataclass(slots=True)
class RiskyRole:
    role_id: int
    name: str
    risks: list[str]
    usernames: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class UncappedChild:
    principal_id: int
    shop_id: int
    username: str
    parent_username: str


def _role_id_of(admin: Mapping[str, Any]) -> int:
    role = admin.get("role")
    raw = role.get("id") if isinstance(role, Mapping) else admin.get("role_id")
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0


async def _representative_admins(session: AsyncSession) -> set[str]:
    names = await session.scalars(
        select(func.lower(ResellerProfile.pg_admin_username)).where(ResellerProfile.pg_admin_username.is_not(None))
    )
    return {str(name) for name in names}


async def risky_roles(
    session: AsyncSession, admins: Sequence[Mapping[str, Any]], roles: Sequence[Mapping[str, Any]]
) -> list[RiskyRole]:
    """Risky roles some representative has now, from admins and full roles the caller already read."""
    representatives = await _representative_admins(session)
    full = {role.get("id"): role for role in roles if "permissions" in role}
    found: dict[int, RiskyRole] = {}
    for admin in admins:
        username, role_id = str(admin.get("username") or ""), _role_id_of(admin)
        role = full.get(role_id)
        if username.lower() not in representatives or role is None or not (risks := role_risks(role)):
            continue
        entry = found.setdefault(role_id, RiskyRole(role_id, str(role.get("name") or role_id), risks))
        entry.usernames.append(username)
    return list(found.values())


async def uncapped_children(session: AsyncSession) -> list[UncappedChild]:
    """Sub-representatives that cannot sell because no volume was ever set for them."""
    query, child = children_query()
    total = func.coalesce(PgAdminSubscription.base_gb, 0) + func.coalesce(PgAdminSubscription.extra_gb_purchased, 0)
    capped = select(PgAdminSubscription.pg_username).where(total > 0)
    rows = (await session.execute(
        query.where(
            or_(child.pg_admin_username.is_(None), child.pg_admin_username.not_in(capped)),
            func.lower(child.billing_mode) != BILLING_MODE_PAYG,
        ).order_by(child.id).limit(LIMIT)
    )).all()
    return [
        UncappedChild(int(row[1].id), int(row[0].user_id), str(row[0].pg_admin_username or f"#{row[0].user_id}"),
                      str((row[4].pg_admin_username if row[4] else None) or "—"))
        for row in rows
    ]


def _pruned(value: Any) -> Any:
    """Without empty grants: the panel lists every action, a role made here only the granted ones."""
    if not isinstance(value, Mapping):
        return value
    kept = {key: _pruned(item) for key, item in value.items()}
    return {key: item for key, item in kept.items() if item not in (None, False, {})}


def _safe_copy(role: Mapping[str, Any]) -> dict[str, Any]:
    changed = {**role, **safe_role_change(role)}
    return {"disconnect_users_when_limited": True, **{key: changed[key] for key in _COPIED if changed.get(key) is not None}}


async def _add_role(client: Any, wanted: Mapping[str, Any]) -> int:
    """The id of a role exactly like ``wanted``: an earlier copy when there is one, else a new one."""
    roles = await client.get_admin_roles_with_limits()
    for role in roles:
        if str(role.get("name") or "").startswith(SAFE_ROLE_NAME) and all(_pruned(role.get(k)) == _pruned(v) for k, v in wanted.items()):
            return int(role["id"])
    taken = {str(role.get("name") or "") for role in roles}
    names = [SAFE_ROLE_NAME, *(f"{SAFE_ROLE_NAME} {number}" for number in range(2, _COPIES))]
    name = next((candidate for candidate in names if candidate not in taken), None)
    if name is None:
        raise RoleRefused(NO_NAME)
    created = await client.create_admin_role({**wanted, "name": name})
    return int(created["id"])


async def make_role_safe(session: AsyncSession, client: Any, role_id: int) -> str:
    """Take the risky rights of ``role_id`` from every representative; returns what was done, in Persian.

    Safe to repeat: a second run finds the finished part done and goes on from there.
    """
    role = await load_editable_role(client, role_id)
    change = safe_role_change(role)
    if not change:
        raise RoleRefused(ALREADY_SAFE)
    representatives = await _representative_admins(session)
    await session.commit()  # The panel is called next; no transaction stays open meanwhile.
    holders = [str(a.get("username") or "") for a in await client.get_admins() if _role_id_of(a) == role_id]
    mine = [name for name in holders if name.lower() in representatives]
    if not mine:
        raise RoleRefused(NOBODY)
    try:
        if len(mine) == len(holders) and role_id not in BUILT_IN_ROLE_IDS:
            await client.modify_admin_role(role_id, change)
            return f"نقش «{role.get('name')}» امن شد"
        copy_id = await _add_role(client, _safe_copy(role))
        await session.execute(update(ResellerPlan).where(ResellerPlan.pg_role_id == role_id).values(pg_role_id=copy_id))
        await session.execute(
            update(ResellerProfile).where(ResellerProfile.pg_role_id == role_id).values(pg_role_id=copy_id)
        )
        await session.commit()
        for username in mine:
            await client.modify_admin(username, {"role_id": copy_id})
    finally:
        # Also after an unknown outcome: signed-in admins must not keep what the role may have lost.
        clear_platform_pg_capability_cache()
    return f"نقش امن «{SAFE_ROLE_NAME}» به {len(mine)} نماینده داده شد؛ نقش «{role.get('name')}» برای بقیهٔ ادمین‌ها تغییری نکرد"


async def add_safe_role(client: Any) -> None:
    """Create the ready-made representative role, unless the panel already has it."""
    await assert_live_owner(client)
    wanted = safe_role()
    await _add_role(client, {key: value for key, value in wanted.items() if key != "name"})
