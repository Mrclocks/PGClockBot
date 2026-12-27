"""Which of its own permissions a representative passes on to a sub-representative.

The limit itself is not stored: ``authz`` reads the parent's permissions with every sub-representative, so
narrowing a parent narrows everybody below it at once, and widening it again gives nothing back that was
not chosen here.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerProfile
from app.services.authz import resolve_shop_permissions_from_profile
from app.services.representative_share_changes import Family
from app.services.representative_shares import ShareError
from app.services.resellers import (
    DEFAULT_FEATURE_PERMS,
    FeaturePerm,
    FeaturePermGroup,
    feature_perm_groups,
    join_perms,
    parent_permission_cap,
    parse_perms,
)

NOT_OFFERED = "یکی از دسترسی‌های انتخاب‌شده را نمایندهٔ بالادست ندارد؛ صفحه را تازه کنید"
# The home page; a shop without it has nothing to open.
ALWAYS_ON = "dashboard"


@dataclass(frozen=True, slots=True)
class PermissionAccess:
    """The permissions a parent can pass on, in display groups, and which of them its sub-representative has."""

    groups: tuple[FeaturePermGroup, ...]
    chosen: frozenset[str]

    @property
    def choices(self) -> list[FeaturePerm]:
        return [perm for group in self.groups for perm in group.perms]


def permissions_to_pass_on(parent: ResellerProfile) -> frozenset[str]:
    """Everything the parent is allowed to do, also while its shop is off."""
    raw = parent.web_permissions
    return frozenset(parse_perms(DEFAULT_FEATURE_PERMS if raw is None else raw))


def first_permissions(parent: ResellerProfile | None) -> str:
    """What a new sub-representative starts with: the usual set, as far as its parent has it."""
    usual = parse_perms(DEFAULT_FEATURE_PERMS)
    if parent is None:
        return join_perms(usual)
    offered = permissions_to_pass_on(parent)
    return join_perms([key for key in usual if key in offered])


def offered_permission_groups(offered: Collection[str]) -> tuple[FeaturePermGroup, ...]:
    """The switches among ``offered``, in the display groups of every permission form."""
    groups = []
    for group in feature_perm_groups():
        perms = tuple(perm for perm in group.perms if perm.key in offered and perm.key != ALWAYS_ON)
        if perms:
            groups.append(FeaturePermGroup(group.title, group.risky, perms))
    return tuple(groups)


def permission_groups_of(profile: ResellerProfile) -> tuple[FeaturePermGroup, ...] | list[FeaturePermGroup]:
    """The switches of one shop's edit page: everything for level 1, the parent's own for a sub-representative."""
    cap = parent_permission_cap(profile)
    return feature_perm_groups() if cap is None else offered_permission_groups(cap)


async def _profile(session: AsyncSession, shop_id: int) -> ResellerProfile:
    found = await session.scalar(
        select(ResellerProfile).where(ResellerProfile.user_id == int(shop_id)).execution_options(populate_existing=True)
    )
    if found is None:
        raise ShareError("نماینده پیدا نشد")
    return found


async def permission_access(session: AsyncSession, family: Family) -> PermissionAccess:
    child = await _profile(session, family.child_shop_id)
    offered = parent_permission_cap(child) or frozenset()
    has = resolve_shop_permissions_from_profile(child) if child.is_active else parse_perms(child.web_permissions)
    return PermissionAccess(offered_permission_groups(offered), frozenset(has or ()) & offered)


async def set_child_permissions(session: AsyncSession, family: Family, keys: Collection[str]) -> PermissionAccess:
    """Give a sub-representative exactly these permissions, all of them among its parent's. Commits."""
    chosen = {str(key) for key in keys} | {ALWAYS_ON}
    offered = permissions_to_pass_on(await _profile(session, family.parent_shop_id)) | {ALWAYS_ON}
    if not chosen <= offered:
        raise ShareError(NOT_OFFERED)
    await write_child_permissions(session, family.child_shop_id, join_perms(chosen))
    await session.commit()
    return await permission_access(session, family)


async def write_child_permissions(session: AsyncSession, child_shop_id: int, saved: str) -> None:
    """Store permissions that were already cut to the parent's own; the caller commits."""
    await session.execute(
        update(ResellerProfile).where(ResellerProfile.user_id == int(child_shop_id))
        .values(web_permissions=saved, bot_permissions=saved, can_approve_receipts="payments" in parse_perms(saved))
        .execution_options(synchronize_session=False)
    )
