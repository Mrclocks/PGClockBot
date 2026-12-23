"""Who may have sub-representatives: a switch the owner sets on the representative, kept here.

PasarGuard's own ``admins.create`` is not used for it: a representative holding that right could
create and change admins in PasarGuard directly, outside every limit this bot keeps.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import OrgPrincipal, ResellerProfile
from app.services.billing import is_payg
from app.services.org_principals import DEPTH_ONE, DEPTH_TWO, STATUS_ACTIVE
from app.services.prepaid_shares import price_for_children

# Server-side fields of the staff dict; always overwritten, so a session cookie cannot carry them.
MAY_CREATE = "can_create_children"
HAS_CHILDREN = "has_children"

OWNER_ONLY = "فقط مالک سیستم می‌تواند اجازهٔ ساخت زیرمجموعه را تغییر دهد"
PAYG_REFUSED = "پلن این نماینده قیمت جدا برای هر گیگ ندارد یا هر کاربر را هم حساب می‌کند؛ نمی‌تواند زیرمجموعه داشته باشد"
NOT_LEVEL_ONE = "این اجازه فقط برای نمایندهٔ سطح ۱ است"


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


async def may_create_children(session: AsyncSession, profile: ResellerProfile) -> bool:
    return bool(profile.can_create_children) and await _can_give_volume(session, profile)


def _is_active_level_one(staff: Mapping[str, Any]) -> bool:
    return (
        staff.get("org_depth") == DEPTH_ONE
        and staff.get("org_status") == STATUS_ACTIVE
        and bool(staff.get("org_principal_id"))
    )


def staff_may_create_children(staff: Mapping[str, Any] | None) -> bool:
    return bool(staff) and _is_active_level_one(staff) and staff.get(MAY_CREATE) is True


def staff_may_manage_children(staff: Mapping[str, Any] | None) -> bool:
    """Creating needs the switch; a representative keeps managing the ones it already has without it."""
    return bool(staff) and _is_active_level_one(staff) and (
        staff.get(MAY_CREATE) is True or staff.get(HAS_CHILDREN) is True
    )


async def children_switch_state(session: AsyncSession, profile: ResellerProfile | None) -> bool | None:
    """The switch as the owner sees it; None hides it where it cannot be turned on."""
    if profile is None or await _depth_of(session, int(profile.id)) != DEPTH_ONE or not await _can_give_volume(session, profile):
        return None
    return bool(profile.can_create_children)


async def _depth_of(session: AsyncSession, profile_id: int) -> int | None:
    return await session.scalar(select(OrgPrincipal.depth).where(OrgPrincipal.reseller_profile_id == profile_id))


async def grant_with_package(session: AsyncSession, profile_id: int) -> None:
    """Turn the switch on for a level-1 shop that paid to move to a package with this right."""
    if await _depth_of(session, profile_id) != DEPTH_ONE:
        return
    await session.execute(update(ResellerProfile).where(ResellerProfile.id == profile_id).values(can_create_children=True))
    await session.commit()


async def set_may_create_children(session: AsyncSession, profile_id: int, *, allow: bool, actor_is_owner: bool) -> bool:
    """Set and commit the switch of one level-1 representative; return the new value."""
    if not actor_is_owner:
        raise ValueError(OWNER_ONLY)
    profile = await session.get(ResellerProfile, int(profile_id))
    if profile is None or await _depth_of(session, int(profile_id)) != DEPTH_ONE:
        raise ValueError(NOT_LEVEL_ONE)
    if allow and not await _can_give_volume(session, profile):
        raise ValueError(PAYG_REFUSED)
    await session.execute(
        update(ResellerProfile).where(ResellerProfile.id == int(profile_id)).values(can_create_children=bool(allow))
    )
    await session.commit()
    return bool(allow)
