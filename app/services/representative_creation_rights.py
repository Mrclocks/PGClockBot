"""Carry over who could create sub-representatives before the owner's switch existed.

Until then PasarGuard's ``admins.create`` decided it, which only the panel knows. The update leaves
the switch of every existing representative undecided (NULL); this pass asks the panel once and
settles it, so nobody loses the right. A panel that does not answer leaves it for the next pass.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import OrgPrincipal, ResellerProfile
from app.services.org_principals import DEPTH_ONE
from app.services.pg_panel_access import pg_panel_allowed
from app.services.pg_role_ceiling import SCOPE_NONE, permission_level
from app.services.representative_warnings import role_id_of

BATCH = 200


def _creates_admins(role: Mapping[str, Any] | None) -> bool:
    if role is None:
        return False
    permissions = role.get("permissions")
    grants = permissions.get("admins") if isinstance(permissions, Mapping) else None
    return role.get("is_owner") is True or (
        isinstance(grants, Mapping) and permission_level(grants.get("create")) > SCOPE_NONE
    )


async def _undecided(session: AsyncSession) -> list[tuple[int, str, bool]]:
    rows = (await session.execute(
        select(ResellerProfile, OrgPrincipal.depth)
        .outerjoin(OrgPrincipal, OrgPrincipal.reseller_profile_id == ResellerProfile.id)
        .where(ResellerProfile.can_create_children.is_(None)).order_by(ResellerProfile.id).limit(BATCH)
    )).all()
    # A representative whose panel access was closed could not create anyone.
    return [
        (int(p.id), str(p.pg_admin_username or "").strip().lower(), depth == DEPTH_ONE and pg_panel_allowed(p))
        for p, depth in rows
    ]


async def settle_creation_rights(session_factory: Callable[[], Any], pg: Any) -> int:
    """Scheduler pass; returns how many switches were settled. Costs one query once all are."""
    async with session_factory() as session:
        waiting = await _undecided(session)
    if not waiting:
        return 0
    roles = {role.get("id"): role for role in await pg.get_admin_roles_with_limits()}
    creators = {
        str(admin.get("username") or "").lower()
        for admin in await pg.get_admins() if _creates_admins(roles.get(role_id_of(admin)))
    }
    allowed = {profile_id for profile_id, name, could in waiting if could and name in creators}
    async with session_factory() as session:
        for value, ids in ((True, allowed), (False, {row[0] for row in waiting} - allowed)):
            # A choice the owner made meanwhile stays.
            await session.execute(
                update(ResellerProfile)
                .where(ResellerProfile.id.in_(ids), ResellerProfile.can_create_children.is_(None))
                .values(can_create_children=value).execution_options(synchronize_session=False)
            )
        await session.commit()
    return len(waiting)
