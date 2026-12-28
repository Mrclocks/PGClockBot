"""Level-1 shops pass volume on to their level-2 child shops within their own ceiling.

A child's ceiling is its own subscription total (``base_gb + added_gb``), the same
number its own panel limit is made from, so there is one source of truth and nothing drifts.
Every change that raises a child's total is checked here against the parent's remaining volume,
under the parent profile lock, after the new total is flushed and before the panel is told. The
parent's own panel limit shrinks by what it passes on (``representative_shares``), so what it used and
what its customers may still use must fit into the rest. A child from before shares existed does not
shrink that limit; its ceiling counts as committed by the parent (``volume_allocation``).

A PAYG parent, or one without a ceiling, is checked against its own total only. One that may sell above
its ceiling still cannot pass on volume its customers bought. A child
without a subscription total is uncapped: it counts as zero for the parent and is listed as a
warning on the parent's capacity page.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import OrgPrincipal, PgAdminSubscription, ResellerProfile
from app.services.billing import GB
from app.services.org_principals import DEPTH_ONE, DEPTH_TWO, STATUS_ACTIVE
from app.services.formatting import format_bytes
from app.services.representative_shares import (
    KEPT_BY_PARENT,
    mark_limits_changed,
    parent_admin_of,
    shares_passed_on,
    total_of,
)
from app.services.volume_allocation import (
    Ceiling,
    VolumeAllocationError,
    child_ceilings_query,
    room_under_lock,
    shop_ceiling,
)

# Bounds the children read for the capacity page warning, and the warning list itself.
CHILDREN_READ_LIMIT = 1000
UNCAPPED_LIST_LIMIT = 50


class ParentVolumeError(ValueError):
    """The parent shop has no room for a child's larger ceiling."""


@dataclass(frozen=True, slots=True)
class UncappedChild:
    shop_id: int
    pg_username: str


async def parent_shop_of(session: AsyncSession, pg_username: str) -> int | None:
    """Shop id of the level-1 parent of the level-2 shop (in any status) whose panel admin is ``pg_username``."""
    child, parent = aliased(OrgPrincipal), aliased(OrgPrincipal)
    child_profile, parent_profile = aliased(ResellerProfile), aliased(ResellerProfile)
    return await session.scalar(
        select(parent_profile.user_id)
        .select_from(child)
        .join(child_profile, child_profile.id == child.reseller_profile_id)
        .join(parent, parent.id == child.parent_id)
        .join(parent_profile, parent_profile.id == parent.reseller_profile_id)
        .where(
            child_profile.pg_admin_username == (pg_username or "").strip(),
            child.depth == DEPTH_TWO,
            or_(child.status == STATUS_ACTIVE, child_profile.shares_parent_package.is_(True)),
            parent.depth == DEPTH_ONE,
        )
        .limit(1)
    )


async def _assert_parent_total_covers(session: AsyncSession, child: str) -> None:
    """Whatever its gate says, a parent cannot pass on more than its own total."""
    parent = await parent_admin_of(session, child)
    sub = await session.scalar(select(PgAdminSubscription).where(PgAdminSubscription.pg_username == parent))
    total, passed_on = total_of(sub), await shares_passed_on(session, parent)
    if total.gb and passed_on.gb + KEPT_BY_PARENT > total.gb:
        raise ParentVolumeError(
            f"حجم نمایندهٔ والد کافی نیست: {passed_on.gb} گیگ به زیرمجموعه‌ها داده می‌شود و سقف خودش {total.gb} گیگ است"
        )


async def assert_parent_has_room(session: AsyncSession, *, pg_username: str, previous_total_gb: int) -> None:
    """Refuse a child's raised ceiling (already flushed) that its parent cannot cover.

    ``previous_total_gb`` is the child's total before the change; a decrease or no change
    always passes. The parent's and the child's panel limits are flagged with it. Raise ``ParentVolumeError`` with an admin-facing message.
    """
    sub = await session.scalar(
        select(PgAdminSubscription).where(PgAdminSubscription.pg_username == (pg_username or "").strip())
    )
    new_total_gb = int(sub.base_gb or 0) + sub.added_gb if sub is not None else 0
    growth_gb = new_total_gb - max(0, int(previous_total_gb or 0))
    parent_shop = await parent_shop_of(session, pg_username)
    if parent_shop is None or growth_gb == 0:
        return
    parent_admin = await parent_admin_of(session, pg_username)
    if growth_gb > 0:
        await _assert_parent_covers(session, pg_username, int(parent_shop), parent_admin, growth_gb)
    if parent_admin is not None:
        await mark_limits_changed(session, pg_username, parent_admin)


async def _assert_parent_covers(
    session: AsyncSession, pg_username: str, parent_shop: int, parent_admin: str | None, growth_gb: int
) -> None:
    await _assert_parent_total_covers(session, pg_username)
    # Read before the limits are flagged: from then on the panel's number is the old split.
    ceiling = await shop_ceiling(session, parent_shop, for_shares=parent_admin is not None)
    if ceiling is not None:
        # The recorded limit, and the ceiling of a child outside the family, already hold the flushed total.
        is_counted = parent_admin is None or not ceiling.is_live
        await _assert_parent_fits(
            session, parent_shop, needed=0 if is_counted else growth_gb * int(GB), ceiling=ceiling, change="تغییر"
        )


async def _assert_parent_fits(
    session: AsyncSession, parent_shop: int, *, needed: int, ceiling: Ceiling, change: str
) -> None:
    """The lock taken here makes a parent's own sales and its children's raises take turns."""
    try:
        committed, size = await room_under_lock(session, parent_shop, needed=needed, ceiling=ceiling)
    except VolumeAllocationError as exc:
        raise ParentVolumeError(exc.message) from None
    if committed + needed > size:
        raise ParentVolumeError(
            "حجم نمایندهٔ والد کافی نیست: "
            f"{format_bytes(committed + needed)} از {format_bytes(size)} با این {change} تخصیص می‌یابد"
        )


async def assert_parent_has_room_for_reenabled(session: AsyncSession, child: OrgPrincipal) -> None:
    """A sub-representative without a share counts again when it is turned on: its whole ceiling must fit.

    The status is already flushed. A share is counted in any status, so turning it on adds nothing.
    """
    profile = await session.get(ResellerProfile, int(child.reseller_profile_id or 0))
    if profile is not None and profile.pg_admin_username and not profile.shares_parent_package:
        await assert_parent_has_room(session, pg_username=profile.pg_admin_username, previous_total_gb=0)


async def assert_child_growth_fits(session: AsyncSession, *, pg_username: str, add_gb: int) -> None:
    """Check ``add_gb`` more for a child before anything is written (the extra-volume purchase)."""
    if isinstance(add_gb, bool) or not isinstance(add_gb, int) or add_gb <= 0:
        return
    parent_shop = await parent_shop_of(session, pg_username)
    if parent_shop is None:
        return
    ceiling = await shop_ceiling(session, int(parent_shop))
    if ceiling is not None:
        await _assert_parent_fits(
            session, int(parent_shop), needed=int(add_gb) * int(GB), ceiling=ceiling, change="خرید"
        )


async def list_uncapped_children(session: AsyncSession, shop_id: int) -> list[UncappedChild]:
    """Children of a level-1 shop without a subscription total (counted as zero)."""
    rows = (await session.execute(child_ceilings_query([int(shop_id)]).limit(CHILDREN_READ_LIMIT))).all()
    uncapped = [int(child_id) for _, child_id, gb in rows if int(gb or 0) <= 0][:UNCAPPED_LIST_LIMIT]
    if not uncapped:
        return []
    names = dict(
        (
            await session.execute(
                select(ResellerProfile.user_id, ResellerProfile.pg_admin_username).where(
                    ResellerProfile.user_id.in_(uncapped)
                )
            )
        ).all()
    )
    return [UncappedChild(shop_id=sid, pg_username=str(names.get(sid) or "")) for sid in uncapped]

