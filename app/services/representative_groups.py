"""Which PasarGuard groups a representative passes on to a sub-representative: reading and changing them.

The limit itself is a role on the panel, made by ``representative_group_roles``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import OrgPrincipalProvision, Plan, ResellerProfile
from app.services.pasarguard import parse_group_ids
from app.services.pg_access import clear_platform_pg_capability_cache
from app.services.pg_role_admin import RoleRefused
from app.services.pg_role_ceiling import RoleCeilingError
from app.services.representative_group_roles import (
    PANEL_ERRORS,
    ROLE_NOT_MADE,
    GroupError,
    child_role_id,
    group_names,
    offered_groups,
)
from app.services.representative_share_changes import Family

logger = logging.getLogger(__name__)

PLAN_LIMIT = 500

UNREADABLE = "گروه‌ها یا نقش‌ها از پاسارگارد خوانده نشد؛ چیزی تغییر نکرد. کمی بعد دوباره تلاش کنید"
NOT_CONFIRMED = "پاسارگارد تغییر گروه‌ها را تأیید نکرد؛ کمی بعد دوباره ذخیره کنید"


@dataclass(frozen=True, slots=True)
class GroupChoice:
    id: int
    name: str
    chosen: bool


@dataclass(frozen=True, slots=True)
class GroupAccess:
    """The groups a parent can pass on, and which of them its sub-representative has."""

    choices: tuple[GroupChoice, ...]
    # It also reaches a group its parent does not have (its parent's role was narrowed later).
    reaches_more: bool = False

    @property
    def is_choosable(self) -> bool:
        return len(self.choices) > 1 or (self.reaches_more and bool(self.choices))

    @property
    def summary(self) -> str:
        return "، ".join(choice.name for choice in self.choices if choice.chosen) or "—"

    def with_chosen(self, group_ids: Collection[int]) -> GroupAccess:
        """The same choices with exactly these ticked."""
        return GroupAccess(tuple(GroupChoice(c.id, c.name, c.id in group_ids) for c in self.choices))


@dataclass(frozen=True, slots=True)
class GroupsChanged:
    names: str
    # Active sale plans of the shop that deliver into a group it no longer has.
    broken_plans: int
    # False when these were its groups already.
    is_new: bool = True


async def _role_of(client: Any, username: str) -> dict[str, Any]:
    """The full role an admin has on the panel right now."""
    admin = await client.get_admin(username)
    role = admin.get("role") if isinstance(admin, dict) else None
    role_id = int((role or {}).get("id") or (admin or {}).get("role_id") or 0)
    full = await client.get_admin_role(role_id) if role_id > 0 else None
    if not isinstance(full, dict) or not full:
        raise GroupError(UNREADABLE)
    return {"id": role_id, **full}


async def _read_roles(client: Any, *usernames: str) -> list[dict[str, Any]]:
    try:
        return list(await asyncio.gather(*(_role_of(client, username) for username in usernames)))
    except PANEL_ERRORS as exc:
        logger.warning("roles of %s unreadable", usernames, exc_info=True)
        raise GroupError(UNREADABLE) from exc


async def group_access(client: Any, parent_admin: str, child_admin: str | None = None) -> GroupAccess:
    """What the parent can pass on; all of it is chosen for a sub-representative that does not exist yet."""
    try:
        roles, names = await asyncio.gather(
            _read_roles(client, *([parent_admin, child_admin] if child_admin else [parent_admin])), group_names(client)
        )
    except PANEL_ERRORS as exc:
        logger.warning("groups of the panel unreadable", exc_info=True)
        raise GroupError(UNREADABLE) from exc
    offered = offered_groups(roles[0], names)
    has = offered_groups(roles[1], names) if child_admin else offered
    choices = tuple(GroupChoice(gid, name, gid in has) for gid, name in offered.items())
    return GroupAccess(choices, reaches_more=not has.keys() <= offered.keys())


async def _remember_role(session: AsyncSession, family: Family, role_id: int) -> None:
    await session.execute(
        update(ResellerProfile).where(ResellerProfile.user_id == family.child_shop_id).values(pg_role_id=role_id)
    )
    await session.execute(
        update(OrgPrincipalProvision)
        .where(OrgPrincipalProvision.principal_id == family.child_principal_id).values(pg_role_id=role_id)
    )
    await session.commit()


async def _broken_plans(session: AsyncSession, shop_id: int, access: GroupAccess) -> int:
    has = {choice.id for choice in access.choices if choice.chosen}
    rows = await session.scalars(
        select(Plan.pg_group_ids)
        .where(Plan.owner_reseller_id == shop_id, Plan.is_active.is_(True), Plan.pg_template_id.is_(None),
               Plan.pg_group_ids.is_not(None))
        .order_by(Plan.id).limit(PLAN_LIMIT)
    )
    return sum(1 for groups in rows if not set(parse_group_ids(groups)) <= has)


async def set_child_groups(session: AsyncSession, family: Family, group_ids: Collection[int], *, client: Any) -> GroupsChanged:
    """Give a sub-representative these groups of its parent; safe to repeat after a lost answer."""
    parent_admin, child_admin = family.parent_admin, family.child_admin
    await session.commit()  # The panel is called next; no transaction stays open meanwhile.
    parent_role, child_role = await _read_roles(client, parent_admin, child_admin)
    try:
        role_id = await child_role_id(client, parent_role=parent_role, base_role=child_role, group_ids=group_ids)
    except (RoleRefused, RoleCeilingError) as exc:
        raise GroupError(str(exc)) from exc
    except PANEL_ERRORS as exc:
        logger.warning("limited role for %s could not be made", child_admin, exc_info=True)
        raise GroupError(ROLE_NOT_MADE) from exc
    if role_id != child_role["id"]:
        try:
            await client.modify_admin(child_admin, {"role_id": role_id})
        except PANEL_ERRORS as exc:
            logger.warning("role of %s could not be changed", child_admin, exc_info=True)
            raise GroupError(NOT_CONFIRMED) from exc
        finally:
            # Also after an unknown outcome: signed-in admins must not keep what the role may have lost.
            clear_platform_pg_capability_cache()
    await _remember_role(session, family, role_id)
    access = await group_access(client, parent_admin, child_admin)
    return GroupsChanged(
        access.summary, await _broken_plans(session, family.child_shop_id, access), is_new=role_id != child_role["id"]
    )
