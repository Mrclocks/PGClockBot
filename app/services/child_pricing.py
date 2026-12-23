"""The parent half of a charge for sub-representatives still billed by their parent's price list.

New price lists cannot be made any more: a sub-representative works with a share of its parent's
package. One set up before that keeps being charged in two steps (``payg_charges.reserve_charge``)
until it is given a share.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import OrgPrincipal, ResellerProfile
from app.services.org_principals import DEPTH_ONE, DEPTH_TWO, STATUS_ACTIVE


async def parent_shop_profile(session: AsyncSession, profile: ResellerProfile) -> ResellerProfile | None:
    """The level-1 shop above this level-2 shop, or ``None`` for any other shop."""
    child = await session.scalar(select(OrgPrincipal).where(
        OrgPrincipal.reseller_profile_id == int(profile.id), OrgPrincipal.depth == DEPTH_TWO,
        OrgPrincipal.status == STATUS_ACTIVE,
    ).limit(1))
    if child is None or not child.parent_id:
        return None
    parent = await session.get(OrgPrincipal, int(child.parent_id))
    if parent is None or int(parent.depth) != DEPTH_ONE or str(parent.status) != STATUS_ACTIVE:
        return None
    if not parent.reseller_profile_id:
        return None
    return await session.get(ResellerProfile, int(parent.reseller_profile_id))
