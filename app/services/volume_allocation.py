"""What a shop on a fixed package may still give its customers.

One rule decides every sale, renewal, volume pack, gift and staff change:

    used by the admin + what its customers may still use + open holds  <=  the admin's own live limit

The first two come from the last count of the panel (``volume_count``); what was given since then is
in ``VolumeHold`` until a later count has seen it. A cancelled or deleted service therefore frees what
was left of it, and never what was used. A shop that would be refused is counted again first, so
volume that came free a minute ago is not refused.

The limit is the admin's live one, without what it passed on to sub-representatives: their admins have
that. While the panel is silent, or has not confirmed a new split, it is the recorded one. A child from
before shares existed is not in its parent's limit, so its ceiling counts for the parent here.
Unlimited services count as zero and are listed as warnings. PAYG shops, shops with
``allow_volume_oversell`` and shops without a limit are not gated. A sub-representative without a
share, or below a stopped representative, may not commit new volume at all (``representative_parent_state``).

Everything that gives volume takes a hold first (``hold_volume``): lock, insert the hold, check the
total including it, commit. ``grant_volume_hold`` keeps it counted once the panel has the volume, in the
commit that records the change; ``release_volume_hold`` drops it after a definite refusal. A hold whose
panel outcome is unknown is left to expire, so a timeout never frees volume the panel may have given.
``scripts/volume_gate_check.py`` fails when a new panel write does not say how it is gated.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from aiogram.types import InputRichMessage
from sqlalchemy import ColumnElement, Select, and_, case, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import OrgPrincipal, PgAdminSubscription, ResellerPlan, ResellerProfile, UserService, VolumeHold
from app.services import pasarguard
from app.services.billing import BILLING_MODE_PAYG, GB, is_payg
from app.services.formatting import format_bytes
from app.services.hand_added import PgCapacityUnreadable, included_by_plan, live_limits_of, read_live_limits
from app.services.numbers import to_fa_digits
from app.services.panel_identity import still_on_panel
from app.services.representative_parent_state import sale_refusal
from app.services.representative_shares import (
    NOTHING,
    Share,
    limits_are_pending,
    own_limits,
    shares_by_parent,
    shares_passed_on,
    unconfirmed_admins,
)
from app.services.rich_report import RichSection, build_rich_report
from app.services.org_principals import DEPTH_TWO, STATUS_ACTIVE
from app.services.volume_count import count_is_stale, get_count_minutes, recount_now

logger = logging.getLogger(__name__)

# Longer than any panel call plus a delivery retry; an unknown outcome is counted until then.
HOLD_TTL = timedelta(hours=2)

CUSTOMER_UNAVAILABLE_MSG = "فعلاً موجود نیست"
LIMIT_UNKNOWN_MSG = "حجم این سرویس مشخص نیست؛ فروش بیش از سقف خاموش است و بدون حجم مشخص نمی‌شود فروخت"
NOT_COUNTED_MSG = "حجم این نماینده از پاسارگارد خوانده نشد؛ اتصال را بررسی کنید و کمی بعد دوباره تلاش کنید"
UNLIMITED_BLOCKED_MSG = "ساخت یا تبدیل به سرویس نامحدود وقتی فروش بیش از سقف خاموش است مجاز نیست"

Audience = Literal["admin", "customer"]


class VolumeAllocationError(Exception):
    """Expected volume-budget rejection; routes translate ``message`` for the audience."""

    def __init__(
        self,
        message: str,
        *,
        allocated_bytes: int | None = None,
        ceiling_bytes: int | None = None,
        for_customer: bool = False,
    ) -> None:
        self.message = message
        self.allocated_bytes = allocated_bytes
        self.ceiling_bytes = ceiling_bytes
        self.for_customer = for_customer
        super().__init__(message)

    def user_message(self) -> str:
        return CUSTOMER_UNAVAILABLE_MSG if self.for_customer else self.message


@dataclass(frozen=True, slots=True)
class AllocationSnapshot:
    shop_id: int
    # None until the shop has been counted.
    allocated_bytes: int | None
    counted_at: datetime | None
    ceiling_bytes: int | None
    allow_oversell: bool
    is_payg: bool
    unlimited_services: list[dict[str, Any]]
    is_oversold: bool


@dataclass(frozen=True, slots=True)
class HeldVolume:
    """Handle of a committed hold, passed back to ``release_volume_hold``."""

    shop_id: int
    key: str


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def format_allocation_full_message(*, allocated_bytes: int, ceiling_bytes: int) -> str:
    """Admin/reseller-facing full message (never shown to end customers)."""
    return f"سقف حجم پر است: {format_bytes(allocated_bytes)} از {format_bytes(ceiling_bytes)}"


def _rejection(message: str, audience: Audience, **numbers: int) -> VolumeAllocationError:
    return VolumeAllocationError(message, for_customer=(audience == "customer"), **numbers)


async def lock_reseller_profile(session: AsyncSession, shop_id: int) -> ResellerProfile | None:
    """Row-lock the shop profile (SELECT ... FOR UPDATE)."""
    return await session.scalar(
        select(ResellerProfile).where(ResellerProfile.user_id == int(shop_id)).with_for_update()
    )


def subscription_ceiling_gb(
    *,
    base_gb: int,
    extra_gb: int,
    plan_included_gb: int = 0,
) -> int:
    """Sales ceiling in GB: recorded base (or plan included when base was never snapshotted) plus extras.

    A shop can have a live panel limit and bought extras while ``base_gb`` stayed 0 (failed snapshot,
    plan with zero included_*, or a renew that cleared base). Counting only extras would keep the
    sales gate at the add-on size and block sales even though the panel has room.
    """
    base = max(0, int(base_gb or 0))
    if base <= 0:
        base = max(0, int(plan_included_gb or 0))
    return base + max(0, int(extra_gb or 0))


async def recorded_ceiling_gb(session: AsyncSession, sub: PgAdminSubscription) -> int:
    """The sold total; a row that never stored its base counts the package's own volume."""
    return subscription_ceiling_gb(
        base_gb=int(sub.base_gb or 0), extra_gb=sub.added_gb,
        plan_included_gb=(await included_by_plan(session, sub)).gb,
    )


async def _recorded_ceiling(session: AsyncSession, sub: PgAdminSubscription) -> int | None:
    total_gb = await recorded_ceiling_gb(session, sub)
    passed_on = await shares_passed_on(session, sub.pg_username)
    return own_limits(Share(gb=total_gb), passed_on).gb * int(GB) if total_gb > 0 else None


@dataclass(frozen=True, slots=True)
class Ceiling:
    """The limit of a shop's own admin; ``is_live`` False is the recorded one.

    ``recorded`` is the recorded one as it was before the panel was asked.
    """

    size: int
    is_live: bool
    recorded: int | None


async def _own_ceiling(session: AsyncSession, profile: ResellerProfile) -> Ceiling | None:
    """None when the shop has none: no subscription, or unlimited.

    A limit missing on the panel next to a recorded one keeps the recorded one: a lost limit must not
    open the shop.
    """
    uname = (profile.pg_admin_username or "").strip()
    if not uname:
        return None
    sub = await session.scalar(
        select(PgAdminSubscription).where(PgAdminSubscription.pg_username == uname)
    )
    if sub is None:
        return None
    recorded = await _recorded_ceiling(session, sub)
    if not await limits_are_pending(session, uname):
        try:
            live = await read_live_limits(pasarguard.get_pg(), uname)
        except PgCapacityUnreadable:
            logger.info("ceiling of shop %s is the recorded one: the panel did not answer", profile.user_id)
        else:
            if live.volume_bytes > 0:
                return Ceiling(live.volume_bytes, is_live=True, recorded=recorded)
    return Ceiling(recorded, is_live=False, recorded=recorded) if recorded else None


async def _ceiling_under_lock(session: AsyncSession, profile: ResellerProfile | None, ceiling: Ceiling) -> int:
    """The ceiling without what was passed on, or taken from the package, since it was read.

    The panel must not be asked while the lock is held, and its number may be the old split.
    """
    uname = (profile.pg_admin_username or "").strip() if profile is not None else ""
    sub = await session.scalar(
        select(PgAdminSubscription).where(PgAdminSubscription.pg_username == uname)
        .execution_options(populate_existing=True)
    )
    now = await _recorded_ceiling(session, sub) if sub is not None else None
    if now is None or ceiling.recorded is None:
        return ceiling.size
    return ceiling.size - max(0, ceiling.recorded - now)


async def ceiling_bytes_for_profile(session: AsyncSession, profile: ResellerProfile) -> int | None:
    ceiling = await _own_ceiling(session, profile)
    return ceiling.size if ceiling is not None else None


async def shop_ceiling(session: AsyncSession, shop_id: int, *, for_shares: bool = False) -> Ceiling | None:
    """The ceiling when the gate applies to this shop, else None.

    ``for_shares``: volume for a sub-representative, which a shop that may oversell cannot take from its customers.
    """
    profile = await session.scalar(
        select(ResellerProfile).where(ResellerProfile.user_id == int(shop_id)).execution_options(populate_existing=True)
    )
    if profile is None or is_payg(profile) or (profile.allow_volume_oversell and not for_shares):
        return None
    return await _own_ceiling(session, profile)


async def assert_shop_may_sell(session: AsyncSession, shop_id: int | None, audience: Audience = "admin") -> None:
    """Refuse new volume of a sub-representative without a share or below a stopped representative."""
    refusal = await sale_refusal(session, int(shop_id)) if shop_id is not None else None
    if refusal is not None:
        raise _rejection(refusal, audience)


def _commits_new_volume(delta_bytes: int | None, *, allow_unlimited: bool) -> bool:
    """False only for a change that adds nothing: a shrink, or a kept unlimited service."""
    return delta_bytes is None or delta_bytes > 0 or (delta_bytes == 0 and not allow_unlimited)


async def shop_is_gated(session: AsyncSession, shop_id: int) -> bool:
    """Whether sales of this shop are held against a volume ceiling."""
    return await shop_ceiling(session, int(shop_id)) is not None


async def sum_open_holds(session: AsyncSession, shop_id: int, *, since: datetime | None) -> int:
    """Volume on its way to the panel, and what it was given after ``since`` (None: nothing was read yet)."""
    total = await session.scalar(
        select(func.coalesce(func.sum(VolumeHold.bytes), 0)).where(VolumeHold.shop_id == int(shop_id), _is_open(since))
    )
    return int(total or 0)


def _is_open(since: Any) -> ColumnElement[bool]:
    waiting = and_(VolumeHold.granted_at.is_(None), VolumeHold.expires_at > _utcnow())
    given = VolumeHold.granted_at.is_not(None) if since is None else VolumeHold.granted_at >= since
    return or_(waiting, given)


def child_ceilings_query(parent_shop_ids: list[int], *, outside_family: bool = False) -> Select[Any]:
    """``(parent_shop_id, child_shop_id, child_ceiling_gb)`` of the level-2 children in any status.

    A disabled child with a share still counts: its customers stay connected and use the volume it
    sold. One from before shares existed counts only while it is active, as it always did.

    ``outside_family`` leaves only those from before shares existed: the others are already missing
    from their parent's own limit. A child's ceiling is its own subscription total; a child without one (or with 0) is
    uncapped: it adds nothing to the parent and is listed as a warning instead.
    """
    child, parent = aliased(OrgPrincipal), aliased(OrgPrincipal)
    child_profile, parent_profile = aliased(ResellerProfile), aliased(ResellerProfile)
    sub_plan, profile_plan = aliased(ResellerPlan), aliased(ResellerPlan)
    # Subscription plan first; otherwise the child's shop profile plan (same as the gate).
    included_gb = case(
        (PgAdminSubscription.plan_id.is_not(None), func.coalesce(sub_plan.included_gb, 0)),
        else_=func.coalesce(profile_plan.included_gb, 0),
    )
    effective_base = case(
        (func.coalesce(PgAdminSubscription.base_gb, 0) > 0, func.coalesce(PgAdminSubscription.base_gb, 0)),
        else_=included_gb,
    )
    total_gb = effective_base + PgAdminSubscription.added_gb
    return (
        select(parent_profile.user_id, child_profile.user_id, total_gb)
        .select_from(child)
        .join(parent, parent.id == child.parent_id)
        .join(parent_profile, parent_profile.id == parent.reseller_profile_id)
        .join(child_profile, child_profile.id == child.reseller_profile_id)
        .outerjoin(PgAdminSubscription, PgAdminSubscription.pg_username == child_profile.pg_admin_username)
        .outerjoin(sub_plan, sub_plan.id == PgAdminSubscription.plan_id)
        .outerjoin(profile_plan, profile_plan.id == child_profile.plan_id)
        .where(
            child.depth == DEPTH_TWO,
            and_(child.status == STATUS_ACTIVE, child_profile.shares_parent_package.is_(False)) if outside_family
            else or_(child.status == STATUS_ACTIVE, child_profile.shares_parent_package.is_(True)),
            parent_profile.user_id.in_([int(x) for x in parent_shop_ids]),
        )
    )


async def child_ceiling_gb_by_parent(
    session: AsyncSession, parent_shop_ids: list[int], *, outside_family: bool = False
) -> dict[int, int]:
    """Sum of capped children's ceilings in GB per parent shop (one query)."""
    totals: dict[int, int] = {}
    rows = await session.execute(child_ceilings_query(parent_shop_ids, outside_family=outside_family))
    for parent_id, _child_id, gb in rows:
        if int(gb or 0) > 0:
            totals[int(parent_id)] = totals.get(int(parent_id), 0) + int(gb)
    return totals


async def sum_child_ceiling_bytes(session: AsyncSession, shop_id: int) -> int:
    """Volume a level-1 shop has passed on to its active level-2 children."""
    return (await child_ceiling_gb_by_parent(session, [int(shop_id)])).get(int(shop_id), 0) * int(GB)


async def committed_by_shop(session: AsyncSession, shop_ids: list[int]) -> dict[int, int]:
    """What each counted shop has committed of its own limit, in 3 queries; a shop never counted is missing."""
    counted = (await session.execute(
        select(ResellerProfile.user_id, ResellerProfile.committed_volume_bytes).where(
            ResellerProfile.user_id.in_(shop_ids), ResellerProfile.committed_counted_at.is_not(None)
        )
    )).all()
    holds = (await session.execute(
        select(VolumeHold.shop_id, func.sum(VolumeHold.bytes))
        .join(ResellerProfile, ResellerProfile.user_id == VolumeHold.shop_id)
        .where(VolumeHold.shop_id.in_(shop_ids), _is_open(ResellerProfile.committed_counted_at))
        .group_by(VolumeHold.shop_id)
    )).all()
    on_the_way = {int(shop_id): int(total or 0) for shop_id, total in holds}
    outside = await child_ceiling_gb_by_parent(session, shop_ids, outside_family=True)
    return {
        int(shop_id): int(committed or 0) + on_the_way.get(int(shop_id), 0) + outside.get(int(shop_id), 0) * int(GB)
        for shop_id, committed in counted
    }


async def committed_bytes(session: AsyncSession, shop_id: int) -> int | None:
    """Everything that counts against the shop's own limit; None while it was never counted."""
    return (await committed_by_shop(session, [int(shop_id)])).get(int(shop_id))


async def list_unlimited_or_unsynced_services(
    session: AsyncSession, shop_id: int, *, limit: int = 50
) -> list[dict[str, Any]]:
    """Services that count as zero and should be warned about on the capacity page."""
    rows = (
        await session.execute(
            select(UserService.id, UserService.pg_username, UserService.quota_data_limit_bytes)
            .where(
                UserService.shop_id == int(shop_id),
                UserService.is_cancelled.is_(False),
                or_(UserService.quota_data_limit_bytes.is_(None), UserService.quota_data_limit_bytes == 0),
            )
            .order_by(UserService.id.desc())
            .limit(int(limit))
        )
    ).all()
    return [
        {"id": int(sid), "pg_username": str(uname or ""), "kind": "unsynced" if limit_b is None else "unlimited"}
        for sid, uname, limit_b in rows
    ]


def _intended_delta(
    delta_bytes: int | None, *, allow_unlimited: bool, audience: Audience
) -> int:
    """Validate the requested change: None is unknown, 0 is an unlimited service."""
    if delta_bytes is None:
        raise _rejection(LIMIT_UNKNOWN_MSG, audience)
    if isinstance(delta_bytes, bool) or not isinstance(delta_bytes, int):
        raise _rejection(LIMIT_UNKNOWN_MSG, audience)
    if delta_bytes == 0 and not allow_unlimited:
        raise _rejection(UNLIMITED_BLOCKED_MSG, audience)
    return delta_bytes


def _assert_fits(allocated: int, ceiling: int, audience: Audience) -> None:
    if allocated > ceiling:
        raise _rejection(
            format_allocation_full_message(allocated_bytes=allocated, ceiling_bytes=ceiling),
            audience,
            allocated_bytes=allocated,
            ceiling_bytes=ceiling,
        )


async def _forget_count(session: AsyncSession, shop_id: int) -> None:
    """An ungated shop takes no holds, so its last count is out of date from its next sale on."""
    forgotten = await session.execute(
        update(ResellerProfile)
        .where(ResellerProfile.user_id == int(shop_id), ResellerProfile.committed_counted_at.is_not(None))
        .values(committed_volume_bytes=None, committed_counted_at=None).execution_options(synchronize_session=False)
    )
    if forgotten.rowcount:
        await session.execute(
            delete(VolumeHold).where(VolumeHold.shop_id == int(shop_id), VolumeHold.granted_at.is_not(None))
        )


async def _count_if_old(session: AsyncSession, shop_id: int, audience: Audience) -> None:
    """The last count decides while it is recent; without any count nothing can be decided."""
    counted_at = await session.scalar(
        select(ResellerProfile.committed_counted_at).where(ResellerProfile.user_id == int(shop_id))
    )
    if not count_is_stale(counted_at, period_minutes=await get_count_minutes(session)):
        return
    if not await recount_now(session, shop_id) and counted_at is None:
        raise _rejection(NOT_COUNTED_MSG, audience)


async def _assert_room(
    session: AsyncSession, shop_id: int, *, needed: int, ceiling: int, audience: Audience
) -> None:
    committed = await committed_bytes(session, shop_id)
    if committed is None:
        raise _rejection(NOT_COUNTED_MSG, audience)
    _assert_fits(committed + needed, ceiling, audience)


async def assert_volume_delta_allowed(
    session: AsyncSession,
    *,
    shop_id: int | None,
    delta_bytes: int | None,
    audience: Audience = "admin",
    allow_unlimited: bool = False,
) -> None:
    """Check without a hold, before an order is created; its delivery holds the volume.

    ``delta_bytes`` None is an unknown limit and 0 an unlimited service; both are refused while
    the gate applies. Negative deltas (shrink) always pass.
    """
    if shop_id is None:
        return
    sid = int(shop_id)
    if _commits_new_volume(delta_bytes, allow_unlimited=allow_unlimited):
        await assert_shop_may_sell(session, sid, audience)
    ceiling = await shop_ceiling(session, sid)
    if ceiling is None:
        return
    delta = _intended_delta(delta_bytes, allow_unlimited=allow_unlimited, audience=audience)
    if delta <= 0:
        return
    await _count_if_old(session, sid, audience)
    try:
        await _assert_room(session, sid, needed=delta, ceiling=ceiling.size, audience=audience)
    except VolumeAllocationError:
        if not await recount_now(session, sid):
            raise
        await _assert_room(session, sid, needed=delta, ceiling=ceiling.size, audience=audience)


async def _take_hold(
    session: AsyncSession, hold: VolumeHold, *, ceiling: Ceiling, audience: Audience
) -> None:
    """Insert the hold and commit it if it fits; the shop's sales take turns on its profile row."""
    profile = await lock_reseller_profile(session, hold.shop_id)
    size = await _ceiling_under_lock(session, profile, ceiling)
    # Savepoint: a refused hold rolls back only itself, never the caller's pending work.
    try:
        async with session.begin_nested():
            expired = and_(
                VolumeHold.shop_id == hold.shop_id, VolumeHold.granted_at.is_(None), VolumeHold.expires_at <= _utcnow()
            )
            await session.execute(delete(VolumeHold).where(or_(VolumeHold.hold_key == hold.hold_key, expired)))
            session.add(hold)
            await session.flush()
            await _assert_room(session, hold.shop_id, needed=0, ceiling=size, audience=audience)
    finally:
        # Ends the profile lock either way; a refusal keeps only the caller's own pending work.
        await session.commit()


async def hold_volume(
    session: AsyncSession,
    *,
    shop_id: int | None,
    delta_bytes: int | None,
    key: str,
    audience: Audience = "admin",
    allow_unlimited: bool = False,
    ttl: timedelta = HOLD_TTL,
) -> HeldVolume | None:
    """Reserve ``delta_bytes`` for an upcoming panel call and commit; None when nothing is held.

    The only way volume is given. Re-using ``key`` replaces the earlier hold (a retried delivery
    does not count twice). A refusal counts the shop again and looks once more.
    """
    if shop_id is None:
        return None
    sid = int(shop_id)
    if _commits_new_volume(delta_bytes, allow_unlimited=allow_unlimited):
        await assert_shop_may_sell(session, sid, audience)
    ceiling = await shop_ceiling(session, sid)
    if ceiling is None:
        await _forget_count(session, sid)
        return None
    delta = _intended_delta(delta_bytes, allow_unlimited=allow_unlimited, audience=audience)
    if delta <= 0:
        return None
    # Ends the caller's transaction: nothing is locked while the panel is counted.
    await session.commit()
    await _count_if_old(session, sid, audience)
    values = {"shop_id": sid, "hold_key": key[:96], "bytes": delta}
    try:
        await _take_hold(
            session, VolumeHold(**values, expires_at=_utcnow() + ttl), ceiling=ceiling, audience=audience
        )
    except VolumeAllocationError:
        if not await recount_now(session, sid):
            raise
        await _take_hold(
            session, VolumeHold(**values, expires_at=_utcnow() + ttl), ceiling=ceiling, audience=audience
        )
    return HeldVolume(shop_id=sid, key=key[:96])


async def room_under_lock(
    session: AsyncSession, shop_id: int, *, needed: int, ceiling: Ceiling
) -> tuple[int, int]:
    """``(committed, ceiling)`` read under the shop's lock, for a caller about to pass ``needed`` bytes on.

    A shop that looks too full is counted again first. The lock lasts until the caller's transaction ends.
    """
    sid = int(shop_id)
    await _count_if_old(session, sid, "admin")
    if (await committed_bytes(session, sid) or 0) + needed > ceiling.size:
        await recount_now(session, sid)
    profile = await lock_reseller_profile(session, sid)
    committed = await committed_bytes(session, sid)
    if committed is None:
        raise _rejection(NOT_COUNTED_MSG, "admin")
    return committed, await _ceiling_under_lock(session, profile, ceiling)


async def grant_volume_hold(session: AsyncSession, hold: HeldVolume | None) -> None:
    """The panel has the volume: count it until a later count has seen it. The caller commits."""
    if hold is not None:
        await session.execute(
            update(VolumeHold).where(VolumeHold.hold_key == hold.key, VolumeHold.granted_at.is_(None))
            # Expired for the previous version, which counted the service row from here on.
            .values(granted_at=func.clock_timestamp(), expires_at=func.clock_timestamp())
            .execution_options(synchronize_session=False)
        )


async def release_volume_hold(session: AsyncSession, hold: HeldVolume | None) -> None:
    """Drop a hold whose volume was never given; the caller commits.

    What an earlier try with the same key did give stays counted.
    """
    if hold is not None:
        await session.execute(
            delete(VolumeHold).where(VolumeHold.hold_key == hold.key, VolumeHold.granted_at.is_(None))
        )


async def record_service_limit(session: AsyncSession, *, shop_id: int, pg_user_id: int, data_limit: int) -> bool:
    """Write a limit just set on the panel into the shop's local service row; False if none."""
    result = await session.execute(
        update(UserService)
        .where(
            UserService.shop_id == int(shop_id),
            UserService.pg_user_id == int(pg_user_id),
            UserService.is_cancelled.is_(False), still_on_panel(),
        )
        .values(quota_data_limit_bytes=max(0, int(data_limit)))
        .execution_options(synchronize_session=False)
    )
    return bool(result.rowcount)


async def build_allocation_snapshot(
    session: AsyncSession, shop_id: int
) -> AllocationSnapshot | None:
    profile = await session.scalar(
        select(ResellerProfile).where(ResellerProfile.user_id == int(shop_id))
    )
    if profile is None:
        return None
    payg = is_payg(profile)
    ceiling = await ceiling_bytes_for_profile(session, profile)
    allocated = await committed_bytes(session, shop_id)
    unlimited = await list_unlimited_or_unsynced_services(session, shop_id)
    allow = bool(getattr(profile, "allow_volume_oversell", True))
    oversold = (
        (not payg)
        and (not allow)
        and ceiling is not None
        and allocated is not None
        and allocated > ceiling
    )
    return AllocationSnapshot(
        shop_id=int(shop_id),
        allocated_bytes=allocated,
        counted_at=profile.committed_counted_at,
        ceiling_bytes=ceiling,
        allow_oversell=allow,
        is_payg=payg,
        unlimited_services=unlimited,
        is_oversold=oversold,
    )


# Shops read at a time by the dashboard, the alerts and the bulk volume change; every shop is covered.
GATED_SHOPS_BATCH = 1000


async def _live_ceilings(
    session: AsyncSession, unames: list[str], admins: Iterable[Mapping[str, Any]]
) -> dict[str, int]:
    """The panel's own limits, for the admins that have one it has confirmed."""
    wanted = set(unames)
    live = {
        name: limit
        for admin in admins
        if (name := str(admin.get("username") or "")) in wanted and (limit := live_limits_of(admin).volume_bytes) > 0
    }
    waiting = await unconfirmed_admins(session, list(live)) if live else set()
    return {name: limit for name, limit in live.items() if name not in waiting}


async def _recorded_ceilings(session: AsyncSession, plan_by_uname: Mapping[str, int]) -> dict[str, int]:
    """The recorded own limits of these admins; one without a subscription or without a total is missing."""
    subs = (await session.execute(
        select(
            PgAdminSubscription.pg_username, PgAdminSubscription.base_gb, PgAdminSubscription.added_gb,
            PgAdminSubscription.plan_id,
        ).where(PgAdminSubscription.pg_username.in_(plan_by_uname))
    )).all()
    plan_of = {str(uname): int(plan_id or 0) or plan_by_uname[str(uname)] for uname, _, _, plan_id in subs}
    included = {
        int(plan_id): int(gb or 0)
        for plan_id, gb in (await session.execute(
            select(ResellerPlan.id, ResellerPlan.included_gb).where(ResellerPlan.id.in_(set(plan_of.values()) - {0}))
        )).all()
    }
    shared = await shares_by_parent(session, [str(uname) for uname, *_ in subs])
    ceilings: dict[str, int] = {}
    for uname, base, extra, _plan_id in subs:
        total = subscription_ceiling_gb(
            base_gb=int(base or 0), extra_gb=int(extra or 0), plan_included_gb=included.get(plan_of[str(uname)], 0)
        )
        if total > 0:
            ceilings[str(uname)] = own_limits(Share(gb=total), shared.get(str(uname), NOTHING)).gb * int(GB)
    return ceilings


async def gated_allocations(
    session: AsyncSession, *, batch: int = GATED_SHOPS_BATCH, admins: Iterable[Mapping[str, Any]] = ()
) -> list[tuple[int, int, int]]:
    """``(shop_id, committed_bytes, ceiling_bytes)`` of every counted, gated shop with a ceiling, 8 queries a batch.

    ``admins`` are the panel's admins as the caller read them; without them the recorded limits count.
    """
    by_name = list(admins)
    found: list[tuple[int, int, int]] = []
    last = 0
    while profiles := (
        await session.execute(
            select(ResellerProfile.user_id, ResellerProfile.pg_admin_username, ResellerProfile.plan_id)
            .where(
                ResellerProfile.user_id > last,
                ResellerProfile.is_active.is_(True),
                ResellerProfile.allow_volume_oversell.is_(False),
                func.lower(ResellerProfile.billing_mode) != BILLING_MODE_PAYG,
                ResellerProfile.pg_admin_username.is_not(None),
            )
            .order_by(ResellerProfile.user_id)
            .limit(int(batch))
        )
    ).all():
        last = int(profiles[-1][0])
        found += await _allocations_of(session, profiles, by_name)
        if len(profiles) < batch:
            break
    return found


async def _allocations_of(
    session: AsyncSession, profiles: Sequence[Any], admins: Iterable[Mapping[str, Any]]
) -> list[tuple[int, int, int]]:
    name_of = {int(shop_id): str(uname).strip() for shop_id, uname, _ in profiles}
    recorded = await _recorded_ceilings(session, {str(uname).strip(): int(plan or 0) for _, uname, plan in profiles})
    live = await _live_ceilings(session, list(recorded), admins)
    committed = await committed_by_shop(session, list(name_of))
    return [
        (shop_id, committed[shop_id], live.get(uname) or recorded[uname])
        for shop_id, uname in name_of.items() if uname in recorded and shop_id in committed
    ]


async def list_oversold_shop_ids(
    session: AsyncSession, *, admins: Iterable[Mapping[str, Any]] = ()
) -> list[int]:
    """Gated shops that committed more than their limit (Owner dashboard)."""
    return [sid for sid, allocated, ceiling in await gated_allocations(session, admins=admins) if allocated > ceiling]


def is_hard_panel_rejection(exc: BaseException) -> bool:
    """True when the panel definitely refused the mutation (safe to release reservation)."""
    from app.services.pasarguard import PasarGuardError

    return isinstance(exc, PasarGuardError) and exc.status_code in (
        400,
        401,
        403,
        404,
        409,
        422,
    )


def apply_oversell_switch(profile: ResellerProfile, *, shown: bool, allow: bool, actor_is_owner: bool) -> None:
    """Apply the edit form's oversell switch; only the platform Owner may change it."""
    if shown and actor_is_owner:
        profile.allow_volume_oversell = bool(allow)


OVERSELL_OWNER_ONLY_MSG = "فقط مالک سیستم می‌تواند فروش بیش از سقف حجم را تغییر دهد"
OVERSELL_PAYG_MSG = "نمایندهٔ مصرفی سقف حجم ندارد"


async def set_shop_oversell(session: AsyncSession, shop_id: int, *, allow: bool, actor_is_owner: bool) -> bool:
    """Set and commit a shop's oversell switch (create form, bot card); return the new value."""
    if not actor_is_owner:
        raise ValueError(OVERSELL_OWNER_ONLY_MSG)
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == int(shop_id)))
    if profile is None:
        raise ValueError("نماینده یافت نشد")
    if is_payg(profile):
        raise ValueError(OVERSELL_PAYG_MSG)
    profile.allow_volume_oversell = bool(allow)
    await session.commit()
    return bool(allow)


async def apply_create_form_oversell(
    session: AsyncSession, shop_id: int | None, *, form_value: object, actor_is_owner: bool
) -> None:
    """Turn oversell on for a shop just created from a form whose switch was checked.

    New shops start with oversell off, so an unchecked switch, a non-owner actor or a PAYG
    shop changes nothing.
    """
    if shop_id is None or not form_value or not actor_is_owner:
        return
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == int(shop_id)))
    if profile is None or is_payg(profile):
        return
    profile.allow_volume_oversell = True
    await session.commit()


VOLUME_ALERT = "volume_alloc"


def threshold_level(allocated_bytes: int, ceiling_bytes: int) -> int:
    """0 below 80%, 1 from 80%, 2 from 100% (integer maths, no float)."""
    if allocated_bytes * 100 >= ceiling_bytes * 100:
        return 2
    return 1 if allocated_bytes * 100 >= ceiling_bytes * 80 else 0


VOLUME_FULL_TITLE = "⛔ سقف حجم فروشگاه پر شد"
VOLUME_NEAR_TITLE = "⚠️ سقف حجم فروشگاه رو به پایان است"
VOLUME_FULL_NOTE = "تا آزاد شدن حجم یا افزایش سقف، فروش جدید ممکن نیست."
VOLUME_NEAR_NOTE = "بیش از ۸۰٪ سقف حجم فروشگاه فروخته شده است."
VOLUME_LEFT_LABEL = "🔋 حجم باقی‌مانده برای فروش"


def _threshold_parts(level: int, allocated_bytes: int, ceiling_bytes: int) -> tuple[str, str, str]:
    """Title, the sentence under it, and the volume still left to sell."""
    left = format_bytes(max(0, ceiling_bytes - allocated_bytes))
    if level >= 2:
        return VOLUME_FULL_TITLE, VOLUME_FULL_NOTE, left
    return VOLUME_NEAR_TITLE, VOLUME_NEAR_NOTE, left


def _threshold_text(level: int, allocated_bytes: int, ceiling_bytes: int) -> str:
    title, note, left = _threshold_parts(level, allocated_bytes, ceiling_bytes)
    return f"<b>{title}</b>\n{VOLUME_LEFT_LABEL}: <b>{to_fa_digits(left)}</b>\n{note}"


def _threshold_rich(level: int, allocated_bytes: int, ceiling_bytes: int) -> InputRichMessage:
    title, note, left = _threshold_parts(level, allocated_bytes, ceiling_bytes)
    return build_rich_report(title, [RichSection(rows=[(VOLUME_LEFT_LABEL, left)])], footer=note)


async def _panel_admins() -> list[dict[str, Any]]:
    try:
        return await pasarguard.get_pg().get_admins()
    except Exception:
        logger.warning("volume alerts use the recorded ceilings: the panel's admins are unreadable", exc_info=True)
        return []


async def volume_threshold_signals(session: AsyncSession) -> list[Any]:
    """One alert per gated shop; it is announced when it reaches 80% or 100% and resets below 80%.

    ``count`` is the level, so ``claim_signal`` announces each level once and a level-0 signal
    clears the state for the next time the shop fills up.
    """
    from app.services.panel_alert_notifications import Signal

    return [
        Signal(
            shop_id=sid,
            alert=VOLUME_ALERT,
            notify_key="notify_panel_capacity",
            count=(level := threshold_level(allocated, ceiling)),
            text=_threshold_text(level, allocated, ceiling),
            path="/resellers",
            rich=_threshold_rich(level, allocated, ceiling) if level else None,
        )
        for sid, allocated, ceiling in await gated_allocations(session, admins=await _panel_admins())
    ]
