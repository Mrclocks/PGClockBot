"""Keep the PasarGuard role of every sub-representative within the role of its representative.

A role is given once, when the sub-representative is made or its groups change. Later the owner may give
the representative a narrower one, change that role, or move the representative to another package. This
module compares the two as they are on the panel and moves a sub-representative that reaches further to a
role that fits: its own with fewer groups, or its parent's when the rest of it is too wide. Nothing is
widened, and repeating a pass whose answer was lost changes nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import OrgPrincipal, OrgPrincipalProvision, ResellerProfile
from app.services.org_principals import DEPTH_TWO
from app.services.pg_access import clear_platform_pg_capability_cache
from app.services.pg_role_admin import RoleRefused
from app.services.pg_role_ceiling import CreatorCeiling, role_excess
from app.services.representative_group_roles import PANEL_ERRORS, group_names
from app.services.representative_role import allowed_groups, role_with_groups
from app.services.representative_warnings import role_id_of
from app.services.staff_notice_card import NoticeCard, NoticeRow

logger = logging.getLogger(__name__)

BATCH = 500
GROUPS_ONLY = ["access.allowed_group_ids"]
NARROWED_NOTE = "گروه‌ها و نقش پاسارگارد این فروشگاه با نمایندهٔ بالادست هماهنگ شد. گروه پلن‌های فروش را بررسی کنید."


@dataclass(frozen=True, slots=True)
class _Pair:
    principal_id: int
    profile_id: int
    child_admin: str
    parent_admin: str


async def _pairs(session: AsyncSession, family_of: str | None, after: int) -> list[_Pair]:
    child, parent, above = aliased(OrgPrincipal), aliased(OrgPrincipal), aliased(ResellerProfile)
    query = (
        select(child.id, ResellerProfile.id, ResellerProfile.pg_admin_username, above.pg_admin_username)
        .join(ResellerProfile, ResellerProfile.id == child.reseller_profile_id)
        .join(parent, parent.id == child.parent_id)
        .join(above, above.id == parent.reseller_profile_id)
        .where(
            child.depth == DEPTH_TWO, child.id > after,
            ResellerProfile.pg_admin_username.is_not(None), above.pg_admin_username.is_not(None),
        )
        .order_by(child.id).limit(BATCH)
    )
    if family_of is not None:
        query = query.where(or_(above.pg_admin_username == family_of, ResellerProfile.pg_admin_username == family_of))
    return [_Pair(int(a), int(b), str(c), str(d)) for a, b, c, d in await session.execute(query)]


def _groups_left(parent: Mapping[str, Any], child: Mapping[str, Any]) -> list[int] | None:
    """The groups both reach; all of the parent's when nothing of the choice is left."""
    offered, has = allowed_groups(parent), allowed_groups(child)
    if offered is None or has is None:
        return has if offered is None else offered
    return [group_id for group_id in has if group_id in offered] or offered


async def fitting_role_id(
    client: Any, parent: Mapping[str, Any], child: Mapping[str, Any], names: Mapping[int, str]
) -> int | None:
    """The role a sub-representative must move to; None while its own fits its parent's."""
    ceiling = CreatorCeiling(is_owner=parent.get("is_owner") is True, **{
        part: parent.get(part) or {} for part in ("permissions", "limits", "access", "features")
    })
    excess = role_excess(ceiling, child)
    if not excess:
        return None
    base = child if excess == GROUPS_ONLY else parent
    role_id = await role_with_groups(client, base, _groups_left(parent, child), names)
    return role_id if role_id != int(child["id"]) else None


async def _remember(session: AsyncSession, pair: _Pair, role_id: int) -> None:
    from app.services.billing_alerts import notify_shop, notify_shop_owner  # the aiogram stack, only when due

    await session.execute(update(ResellerProfile).where(ResellerProfile.id == pair.profile_id).values(pg_role_id=role_id))
    await session.execute(
        update(OrgPrincipalProvision)
        .where(OrgPrincipalProvision.principal_id == pair.principal_id).values(pg_role_id=role_id)
    )
    await session.commit()
    profile = await session.get(ResellerProfile, pair.profile_id)
    card = NoticeCard(
        "🧩 دسترسی فروشگاه تغییر کرد", [NoticeRow("👤", "فروشگاه", pair.child_admin, verbatim=True)], notes=[NARROWED_NOTE],
    )
    await notify_shop(session, profile, card)
    await notify_shop_owner(session, profile, card)


async def _follow(session: AsyncSession, client: Any, pair: _Pair, roles: Mapping[str, Any], names: Mapping[int, str]) -> bool:
    parent, child = roles.get(pair.parent_admin.lower()), roles.get(pair.child_admin.lower())
    role_id = await fitting_role_id(client, parent, child, names) if parent and child else None
    if role_id is None or role_id_of(await client.get_admin(pair.child_admin) or {}) != int(child["id"]):
        return False  # Fits, or somebody changed it since the list was read.
    try:
        await client.modify_admin(pair.child_admin, {"role_id": role_id})
    finally:
        # Also after an unknown outcome: a signed-in admin must not keep what the role may have lost.
        clear_platform_pg_capability_cache()
    await _remember(session, pair, role_id)
    return True


async def follow_parent_roles(session: AsyncSession, client: Any, *, family_of: str | None = None) -> int:
    """Narrow whoever reaches further than its representative; returns how many moved. Commits.

    ``family_of`` checks only the sub-representatives this admin has, or is.
    """
    moved, last_id = 0, 0
    roles: dict[str, Any] | None = None
    names: dict[int, str] = {}
    while pairs := await _pairs(session, family_of, last_id):
        await session.commit()  # Nothing stays open while the panel answers.
        if roles is None:
            by_id = {int(role["id"]): role for role in await client.get_admin_roles_with_limits()}
            roles = {str(a.get("username") or "").lower(): by_id.get(role_id_of(a)) for a in await client.get_admins()}
            names = await group_names(client)
        for pair in pairs:
            try:
                moved += await _follow(session, client, pair, roles, names)
            except (*PANEL_ERRORS, RoleRefused):
                logger.warning("role of sub-representative %s could not follow its parent", pair.child_admin, exc_info=True)
        last_id = pairs[-1].principal_id
    return moved


async def follow_family_now(session: AsyncSession, client: Any, admin: str | None) -> None:
    """Right after a role changed; what fails here is repeated by the scheduler."""
    try:
        if admin:
            await follow_parent_roles(session, client, family_of=admin)
    except PANEL_ERRORS:
        logger.warning("roles in the family of %s not checked yet", admin, exc_info=True)
