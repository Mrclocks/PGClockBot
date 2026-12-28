"""Hand the customers of a closed sub-representative to the representative above it.

The panel takes what each moved user has used off the old owner's counter and adds it to the new owner's, and
the new owner answers for what that user may still use. The parent gets exactly the volume for that: its share comes back with the
sub-representative, less what customers who are gone had used of it. Otherwise making, using up and deleting
a sub-representative would be free volume. The correction lives in ``carried_gb``, so it ends with the period
the traffic was used in.

While users move the parent has enough volume that nobody is cut, and a volume hold keeps that volume from
being sold. What was changed is remembered in the closing's own memory, so a closing that stops half-way is
settled for the users who did move.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import OrgPrincipal, PgAdminSubscription, ResellerProfile, VolumeHold
from app.services.billing import GB, is_payg
from app.services.bot_migration.shop_handover import remember_for_billing
from app.services.hand_added import included_by_plan, live_limits_of, read_hand_added
from app.services.org_principals import DEPTH_TWO
from app.services.payg_reconcile import panel_user
from app.services.representative_shares import mark_limits_changed, total_of
from app.services.shop_closing_errors import ShopNotClosed
from app.services.usage_rates import shift_usage_rates
from app.services.volume_count import forget_recent_count

HOLD_TTL = timedelta(days=1)
PARENT_STOPPED_MSG = (
    "نمایندهٔ بالادست در پاسارگارد فعال نیست یا حجمش تمام شده است و مشتری‌ها با انتقال به او قطع می‌شوند؛ "
    "اول او را تمدید یا فعال کنید، بعد دوباره حذف کنید."
)


@dataclass(frozen=True, slots=True)
class Receiver:
    """The representative above the closed shop."""

    shop_id: int
    admin: str


@dataclass(slots=True)
class Volumes:
    """Users of one admin together, in bytes: what they used, may still use, and need in all."""

    used: int = 0
    left: int = 0

    @property
    def needed(self) -> int:
        return self.used + self.left

    @classmethod
    def of(cls, users: Iterable[dict[str, Any]]) -> Volumes:
        whole = cls()
        for user in users:
            used, limit = _bytes(user.get("used_traffic")), _bytes(user.get("data_limit"))
            whole.used += used
            whole.left += max(0, limit - used)
        return whole


@dataclass(slots=True)
class ParentPlan:
    """What the closing gives the parent, kept as plain numbers in the closing's memory."""

    to_shop: int
    to_admin: str
    # False for a parent without a volume limit: there is nothing to correct then.
    is_limited: bool = False
    in_family: bool = False
    renew_generation: int = 0
    # Lent to the parent while users move.
    lent_gb: int = 0
    # The change that stays once the sub-representative is gone.
    stays_gb: int = 0
    child_used: int = 0
    users_used: int = 0
    users_left: int = 0
    # The admin was already deleted: the panel then adds nothing to the new owner's counter.
    is_ownerless: bool = False

    @classmethod
    def read(cls, saved: dict[str, Any]) -> ParentPlan | None:
        return cls(**saved["parent"]) if saved.get("parent") else None

    def as_saved(self) -> dict[str, Any]:
        return asdict(self)


def _bytes(value: Any) -> int:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) and value > 0 else 0


def _ceil_gb(value: int) -> int:
    return -(-max(0, value) // int(GB))


def _hold_key(closed_shop: int) -> str:
    return f"shop_closing:{closed_shop}"


async def receiver_of(session: AsyncSession, profile: ResellerProfile) -> Receiver | None:
    """The representative above a sub-representative; None for everybody else, whose customers the main shop takes."""
    principal = await session.scalar(select(OrgPrincipal).where(OrgPrincipal.reseller_profile_id == int(profile.id)))
    if principal is None or int(principal.depth) != DEPTH_TWO:
        return None
    parent = await session.scalar(
        select(ResellerProfile).join(OrgPrincipal, OrgPrincipal.reseller_profile_id == ResellerProfile.id)
        .where(OrgPrincipal.id == principal.parent_id)
    )
    name = (parent.pg_admin_username or "").strip() if parent is not None else ""
    return Receiver(int(parent.user_id), name) if name else None


async def _subscription(session: AsyncSession, admin: str) -> PgAdminSubscription | None:
    return await session.scalar(
        select(PgAdminSubscription).where(PgAdminSubscription.pg_username == admin)
        .execution_options(populate_existing=True)
    )


async def _profile(session: AsyncSession, shop_id: int) -> ResellerProfile | None:
    return await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == int(shop_id)))


async def _used_before(session: AsyncSession, closed_shop: int, child: dict[str, Any] | None, users: Volumes) -> int:
    """What the sub-representative's customers used in this period, gone ones included."""
    if child is not None:
        return max(users.used, _bytes(child.get("used_traffic")))
    # Its admin and counter are gone; the last count of the shop is «used + may still use».
    counted = await session.scalar(
        select(ResellerProfile.committed_volume_bytes).where(ResellerProfile.user_id == closed_shop)
    )
    return max(users.used, _bytes(counted) - users.left)


def _change_for_parent(plan: ParentPlan, *, live: int, used: int, child_total_gb: int, child_added: int) -> None:
    """Set what is lent and what stays, so that the parent's limit never falls below what it will have used."""
    arrives = 0 if plan.is_ownerless else plan.users_used
    lost = plan.child_used - arrives
    back_gb = child_total_gb if plan.in_family else 0
    added_gb = child_added // int(GB) if plan.in_family else 0
    needed_gb = _ceil_gb(used + arrives) + 1
    plan.lent_gb = max(0, _ceil_gb(used + arrives + plan.users_left) + 1 - live // int(GB))
    plan.stays_gb = max(added_gb - _ceil_gb(lost), needed_gb - back_gb - live // int(GB))


async def lend_to_parent(
    session: AsyncSession, pg: Any, receiver: Receiver, *, closed_shop: int, child: dict[str, Any] | None,
    child_admin: str, users: list[dict[str, Any]],
) -> ParentPlan:
    """Work out the parent's volume and raise its recorded limit for the move; the caller saves and commits.

    ``child`` is the closed shop's admin, read before ``users``.
    """
    admin = await pg.get_admin(receiver.admin)
    if not isinstance(admin, dict) or admin.get("status") != "active":
        raise ShopNotClosed(PARENT_STOPPED_MSG)
    parent = await _profile(session, receiver.shop_id)
    moving = Volumes.of(users)
    plan = ParentPlan(
        receiver.shop_id, receiver.admin, users_used=moving.used, users_left=moving.left, is_ownerless=child is None,
        child_used=await _used_before(session, closed_shop, child, moving),
    )
    if parent is not None and is_payg(parent):
        rows = [user for user in map(panel_user, users) if user is not None]
        await remember_for_billing(session, receiver.shop_id, rows)
    sub, live = await _subscription(session, receiver.admin), live_limits_of(admin).volume_bytes
    if sub is None or live <= 0:
        return plan
    if int(sub.base_gb or 0) <= 0:
        sub.base_gb = (await included_by_plan(session, sub)).gb
    if total_of(sub).gb <= 0:
        return plan
    child_profile, child_sub = await _profile(session, closed_shop), await _subscription(session, child_admin)
    plan.is_limited, plan.renew_generation = True, int(sub.renew_generation or 0)
    plan.in_family = bool(child_profile is not None and child_profile.shares_parent_package)
    _change_for_parent(
        plan, live=live, used=_bytes(admin.get("used_traffic")), child_total_gb=total_of(child_sub).gb,
        child_added=(await read_hand_added(session, pg, child_admin)).volume_bytes if child is not None else 0,
    )
    if plan.lent_gb:
        sub.carried_gb = int(sub.carried_gb or 0) + plan.lent_gb
        await session.execute(delete(VolumeHold).where(VolumeHold.hold_key == _hold_key(closed_shop)))
        session.add(VolumeHold(
            shop_id=receiver.shop_id, hold_key=_hold_key(closed_shop), bytes=plan.lent_gb * int(GB),
            expires_at=datetime.now(timezone.utc) + HOLD_TTL,
        ))
        await mark_limits_changed(session, receiver.admin)
    return plan


async def _settle(session: AsyncSession, plan: ParentPlan, closed_shop: int, *, change_gb: int, arrived: int) -> None:
    """Take back what was lent and write what stays; traffic that came with the users is never billed again."""
    await session.execute(delete(VolumeHold).where(VolumeHold.hold_key == _hold_key(closed_shop)))
    parent, sub = await _profile(session, plan.to_shop), await _subscription(session, plan.to_admin)
    if parent is not None and is_payg(parent) and arrived:
        await shift_usage_rates(
            session, plan.to_shop, above=int(parent.billing_watermark_bytes or 0), by=arrived
        )
        await session.execute(
            update(ResellerProfile).where(ResellerProfile.id == parent.id)
            .values(billing_watermark_bytes=func.coalesce(ResellerProfile.billing_watermark_bytes, 0) + arrived)
            .execution_options(synchronize_session="fetch")
        )
    # A renewal in between emptied the counters and set the volume anew.
    if plan.is_limited and sub is not None and int(sub.renew_generation or 0) == plan.renew_generation:
        sub.carried_gb = int(sub.carried_gb or 0) - plan.lent_gb + change_gb
        await session.flush()
    await mark_limits_changed(session, plan.to_admin)
    await forget_recent_count(session, [plan.to_admin])


async def settle_closed(session: AsyncSession, plan: ParentPlan, closed_shop: int) -> None:
    """The sub-representative is gone and its share is the parent's again; the caller commits it with the removal."""
    await _settle(
        session, plan, closed_shop, change_gb=plan.stays_gb, arrived=0 if plan.is_ownerless else plan.users_used
    )


async def settle_kept(
    session: AsyncSession, plan: ParentPlan, closed_shop: int, *, child: dict[str, Any] | None,
    rest: list[dict[str, Any]],
) -> int:
    """The sub-representative stays: its share shrinks by what the moved users need, in gigabytes returned.

    The panel took their traffic off its counter and put it on the parent's, and the volume a user needs in
    all does not change by using it: the share that leaves with them is the difference to the start.
    """
    still = Volumes.of(rest)
    used = _bytes(child.get("used_traffic")) if child is not None else plan.child_used - plan.users_used
    moved_gb = _ceil_gb(plan.users_used + plan.users_left - still.needed)
    profile = await _profile(session, closed_shop)
    sub = await _subscription(session, (profile.pg_admin_username or "").strip()) if profile is not None else None
    if moved_gb and sub is not None and total_of(sub).gb > 0:
        # At least one gigabyte stays: nothing at all would mean «unlimited».
        moved_gb = min(moved_gb, total_of(sub).gb - 1)
        sub.carried_gb = int(sub.carried_gb or 0) - moved_gb
        await session.flush()
    if profile is not None and profile.committed_volume_bytes is not None:
        profile.committed_volume_bytes = max(0, used) + still.left
    arrived = 0 if plan.is_ownerless else min(plan.users_used, max(0, plan.child_used - used))
    await _settle(session, plan, closed_shop, change_gb=0, arrived=arrived)
    return moved_gb
