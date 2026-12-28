"""Who may have sub-representatives and how many: what the representative's package says, read live.

Whoever had the right before packages alone decided it keeps it (``ResellerProfile.can_create_children``)
until its package changes; ``keepers`` lists them for the owner.

PasarGuard's own ``admins.create`` is not used for it: a representative holding that right could
create and change admins in PasarGuard directly, outside every limit this bot keeps.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import OrgPrincipal, ResellerPlan, ResellerProfile
from app.services.billing import is_payg
from app.services.numbers import to_fa_digits
from app.services.org_principals import DEPTH_ONE, DEPTH_TWO, STATUS_ACTIVE
from app.services.package_children import ANY_NUMBER, package_children_limit, package_lets_children
from app.services.prepaid_shares import price_for_children

# Server-side fields of the staff dict; always overwritten, so a session cookie cannot carry them.
MAY_CREATE = "can_create_children"
HAS_CHILDREN = "has_children"

NOT_IN_PACKAGE = "پلن شما اجازهٔ ساخت زیرمجموعهٔ تازه ندارد؛ با تغییر پلن باز می‌شود"
NO_GB_PRICE = "پلن مصرفی شما برای زیرمجموعه قیمت هر گیگ ندارد؛ از مدیر اصلی بخواهید تعیینش کند"
PACKAGE_IS_FULL = "پلن شما تا {limit} زیرمجموعه دارد و همه ساخته شده‌اند"
KEEPERS_LISTED = 50


@dataclass(frozen=True, slots=True)
class CreationState:
    """Whether one more sub-representative may be made now; ``limit`` zero is any number."""

    made: int
    limit: int
    refusal: str | None


@dataclass(frozen=True, slots=True)
class Keeper:
    """A representative that still has the right although its package does not give it."""

    user_id: int
    username: str


async def attach_family_rights(session: AsyncSession, staff: Mapping[str, Any]) -> dict[str, Any]:
    """A copy of ``staff`` with the live answer to: may it create sub-representatives, does it have any."""
    out = {**staff, MAY_CREATE: False, HAS_CHILDREN: False}
    if out.get("org_depth") != DEPTH_ONE or not out.get("org_principal_id"):
        return out
    child = aliased(OrgPrincipal)
    has_children = (
        select(child.id).where(child.parent_id == OrgPrincipal.id, child.depth == DEPTH_TWO).correlate(OrgPrincipal).exists()
    )
    row = (await session.execute(
        select(ResellerProfile, has_children)
        .select_from(OrgPrincipal)
        .outerjoin(ResellerProfile, ResellerProfile.id == OrgPrincipal.reseller_profile_id)
        .where(OrgPrincipal.id == int(out["org_principal_id"]))
    )).first()
    if row is not None:
        profile, out[HAS_CHILDREN] = row[0], bool(row[1])
        out[MAY_CREATE] = profile is not None and await may_create_children(session, profile)
    return out


async def _can_give_volume(session: AsyncSession, profile: ResellerProfile) -> bool:
    """A fixed package is split; a PAYG representative needs a price per gigabyte to buy the volume at."""
    return not is_payg(profile) or await price_for_children(session, profile) > 0


async def _package_of(session: AsyncSession, profile: ResellerProfile) -> ResellerPlan | None:
    return await session.get(ResellerPlan, int(profile.plan_id)) if profile.plan_id else None


async def may_create_children(session: AsyncSession, profile: ResellerProfile) -> bool:
    """The right of a level-1 shop, from its package or kept from before; the number is checked apart."""
    return await creation_refusal(session, profile) is None


async def level_one_may_create(session: AsyncSession, shop_id: int) -> bool:
    """Whether this shop is an active level-1 representative with that right."""
    profile = await session.scalar(
        select(ResellerProfile).join(OrgPrincipal, OrgPrincipal.reseller_profile_id == ResellerProfile.id).where(
            ResellerProfile.user_id == int(shop_id), OrgPrincipal.depth == DEPTH_ONE, OrgPrincipal.status == STATUS_ACTIVE,
        ).limit(1)
    )
    return profile is not None and await may_create_children(session, profile)


async def creation_refusal(session: AsyncSession, profile: ResellerProfile) -> str | None:
    """Why this level-1 shop may not have sub-representatives at all; ``None`` when it may."""
    if not (package_lets_children(await _package_of(session, profile)) or profile.can_create_children):
        return NOT_IN_PACKAGE
    return None if await _can_give_volume(session, profile) else NO_GB_PRICE


async def creation_state(session: AsyncSession, principal_id: int) -> CreationState:
    """What the package of this level-1 representative leaves for another sub-representative."""
    profile = await session.scalar(
        select(ResellerProfile).join(OrgPrincipal, OrgPrincipal.reseller_profile_id == ResellerProfile.id)
        .where(OrgPrincipal.id == int(principal_id), OrgPrincipal.depth == DEPTH_ONE)
    )
    made = int(await session.scalar(
        select(func.count()).select_from(OrgPrincipal)
        .where(OrgPrincipal.parent_id == int(principal_id), OrgPrincipal.depth == DEPTH_TWO)
    ) or 0)
    refusal = await creation_refusal(session, profile) if profile is not None else NOT_IN_PACKAGE
    if refusal is not None:
        return CreationState(made, ANY_NUMBER, refusal)
    limit = package_children_limit(await _package_of(session, profile))
    is_full = limit != ANY_NUMBER and made >= limit
    return CreationState(made, limit, PACKAGE_IS_FULL.format(limit=to_fa_digits(limit)) if is_full else None)


async def keepers(session: AsyncSession) -> list[Keeper]:
    """Representatives that lose the right with their next package, unless the owner gives it to the present one."""
    rows = await session.execute(
        select(ResellerProfile, ResellerPlan)
        .join(OrgPrincipal, OrgPrincipal.reseller_profile_id == ResellerProfile.id)
        .outerjoin(ResellerPlan, ResellerPlan.id == ResellerProfile.plan_id)
        .where(
            OrgPrincipal.depth == DEPTH_ONE, ResellerProfile.can_create_children.is_(True),
            func.coalesce(ResellerPlan.can_create_children, False).is_(False),
        )
        .order_by(ResellerProfile.id).limit(KEEPERS_LISTED)
    )
    return [Keeper(int(profile.user_id), str(profile.pg_admin_username or profile.user_id)) for profile, _plan in rows]


def _is_active_level_one(staff: Mapping[str, Any]) -> bool:
    return (
        staff.get("org_depth") == DEPTH_ONE
        and staff.get("org_status") == STATUS_ACTIVE
        and bool(staff.get("org_principal_id"))
    )


def staff_may_create_children(staff: Mapping[str, Any] | None) -> bool:
    return bool(staff) and _is_active_level_one(staff) and staff.get(MAY_CREATE) is True


def staff_may_manage_children(staff: Mapping[str, Any] | None) -> bool:
    """Creating needs the package; a representative keeps managing the ones it already has without it."""
    return bool(staff) and _is_active_level_one(staff) and (
        staff.get(MAY_CREATE) is True or staff.get(HAS_CHILDREN) is True
    )
