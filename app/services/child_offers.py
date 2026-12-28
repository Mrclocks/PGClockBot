"""Which packages a representative can really give a new customer now: a free place, free volume, users and credit.

For showing only: a request checks everything again under the shop's lock (``child_applications``). An unreadable
panel hides nothing here, because the request itself then says that it cannot be decided.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChildPackage, OrgPrincipal, PgAdminSubscription, ResellerProfile
from app.services.billing import is_payg, payg_spendable_for_charges
from app.services.child_application_holds import held_for_applications
from app.services.child_packages import PackageGroup, offered_groups
from app.services.hand_added import PgCapacityUnreadable, hand_added_in, read_live_limits, with_added
from app.services.org_principals import DEPTH_ONE
from app.services.package_children import ANY_NUMBER
from app.services.pasarguard import get_pg
from app.services.prepaid_shares import price_for_children
from app.services.representative_rights import creation_state
from app.services.representative_share_changes import Room, assert_fits_room
from app.services.representative_shares import KEPT_BY_PARENT, Share, ShareError, shares_passed_on, total_of

NOT_AFFORDABLE = "اعتبار کیف پول شما برای خرید حجم این پلن کافی نیست"
PLACES_HELD = "درخواست‌های باز همهٔ جاهای خالی پلن شما را گرفته‌اند"


async def place_refusal(session: AsyncSession, profile: ResellerProfile) -> str | None:
    """Why the package leaves no place for one more, with open requests counted; ``None`` when there is one."""
    principal_id = await session.scalar(
        select(OrgPrincipal.id).where(OrgPrincipal.reseller_profile_id == profile.id, OrgPrincipal.depth == DEPTH_ONE)
    )
    state = await creation_state(session, int(principal_id or 0))
    if state.refusal is not None or state.limit == ANY_NUMBER:
        return state.refusal
    held = await held_for_applications(session, int(profile.user_id))
    return PLACES_HELD if state.made + held.places >= state.limit else None


@dataclass(frozen=True, slots=True)
class FreeNow:
    room: Room
    # What a PAYG representative's wallet still buys; ``None`` for a package that is split.
    affordable_gb: int | None = None

    def refusal(self, package: ChildPackage) -> str | None:
        """Why this package cannot be given now, in the representative's words."""
        if self.affordable_gb is not None and int(package.gb) > self.affordable_gb:
            return NOT_AFFORDABLE
        try:
            assert_fits_room(Share(gb=int(package.gb), users=int(package.users)), self.room)
        except ShareError as exc:
            return str(exc)
        return None


async def _affordable_gb(session: AsyncSession, profile: ResellerProfile, waiting_gb: int) -> int | None:
    if not is_payg(profile):
        return None
    price = await price_for_children(session, profile)
    return max(0, await payg_spendable_for_charges(session, profile)) // price - waiting_gb if price else 0


async def _free_now(session: AsyncSession, profile: ResellerProfile, pg: Any) -> FreeNow:
    """The most that can be free now; what the representative's own customers hold is not read here."""
    admin = str(profile.pg_admin_username)
    await session.commit()  # Nothing stays open while the panel answers.
    try:
        live = await read_live_limits(pg, admin)
    except PgCapacityUnreadable:
        return FreeNow(Room(None, None))
    added = await hand_added_in(session, admin, live)
    sub = await session.scalar(select(PgAdminSubscription).where(PgAdminSubscription.pg_username == admin))
    total, given = with_added(total_of(sub), added), await shares_passed_on(session, admin)
    held = (await held_for_applications(session, int(profile.user_id))).share

    def free(whole: int, passed_on: int, waiting: int) -> int | None:
        return max(0, whole - passed_on - waiting - KEPT_BY_PARENT) if whole else None

    room = Room(gb=free(total.gb, given.gb, held.gb), users=free(total.users, given.users, held.users))
    return FreeNow(room, await _affordable_gb(session, profile, held.gb))


async def misfits(session: AsyncSession, profile: ResellerProfile, packages: Sequence[ChildPackage]) -> dict[int, str]:
    """Why some of these packages cannot be given now, by id; reads the representative's limits from the panel once."""
    if not packages:
        return {}
    free = await _free_now(session, profile, get_pg())
    refusals = {int(package.id): free.refusal(package) for package in packages}
    return {package_id: refusal for package_id, refusal in refusals.items() if refusal is not None}


async def offered_now(session: AsyncSession, profile: ResellerProfile) -> list[PackageGroup]:
    """What the shop's customers are shown, below its categories; empty while nothing can be given."""
    if await place_refusal(session, profile) is not None:
        return []
    groups = await offered_groups(session, int(profile.user_id))
    unfit = await misfits(session, profile, [package for group in groups for package in group.packages])
    kept = [replace(group, packages=[p for p in group.packages if int(p.id) not in unfit]) for group in groups]
    return [group for group in kept if group.packages]
