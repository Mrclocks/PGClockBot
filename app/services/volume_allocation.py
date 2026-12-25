"""Volume allocation gate for fixed-plan reseller shops.

Ceiling is the admin's live volume limit on the panel plus what it passed on to sub-representatives,
so volume changed there by hand counts at once; while the panel cannot be read, or has not confirmed a
new split, it is the recorded total (base_gb + extra_gb_purchased). Allocation is the SQL
sum of non-cancelled ``UserService.quota_data_limit_bytes`` of the shop, its live
``VolumeHold`` rows, ``ResellerProfile.external_allocated_bytes`` (panel users without a
local row, counted by ``volume_allocation_external``) and, for a level-1 shop, the ceilings of
its active level-2 child shops (their subscription totals; see ``volume_allocation_cascade``). Unlimited (0) and unsynced (NULL) services count as zero and are listed as
warnings. PAYG shops, shops with ``allow_volume_oversell`` and shops without a ceiling (no
subscription, or an unlimited one) are not gated. A sub-representative without a share, or below a
stopped representative, may not commit new volume at all (``representative_parent_state``).

A sale that is about to call the panel takes a hold first (``hold_volume``): lock, insert the
hold, check the total including it, commit. The hold is released in the same commit that writes
the service's new limit, or right away on a definite panel failure. A hold whose panel outcome
is unknown is left to expire, so a timeout never frees volume the panel may have granted.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from aiogram.types import InputRichMessage
from sqlalchemy import Select, case, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import OrgPrincipal, PgAdminSubscription, ResellerPlan, ResellerProfile, UserService, VolumeHold
from app.services import pasarguard
from app.services.billing import BILLING_MODE_PAYG, GB, is_payg
from app.services.formatting import format_bytes
from app.services.hand_added import PgCapacityUnreadable, included_by_plan, live_limits_of, read_live_limits
from app.services.numbers import to_fa_digits
from app.services.representative_parent_state import sale_refusal
from app.services.representative_shares import (
    NOTHING,
    limits_are_pending,
    shares_by_parent,
    shares_passed_on,
    unconfirmed_admins,
)
from app.services.rich_report import RichSection, build_rich_report
from app.services.org_principals import DEPTH_TWO, STATUS_ACTIVE

logger = logging.getLogger(__name__)

# Longer than any panel call plus a delivery retry; an unknown outcome is counted until then.
HOLD_TTL = timedelta(hours=2)

CUSTOMER_UNAVAILABLE_MSG = "فعلاً موجود نیست"
LIMIT_UNKNOWN_MSG = "حجم این سرویس مشخص نیست؛ فروش بیش از سقف خاموش است و بدون حجم مشخص نمی‌شود فروخت"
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
    allocated_bytes: int
    external_allocated_bytes: int
    external_synced_at: datetime | None
    ceiling_bytes: int | None
    allow_oversell: bool
    is_payg: bool
    expired_held_bytes: int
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
        base_gb=int(sub.base_gb or 0), extra_gb=int(sub.extra_gb_purchased or 0),
        plan_included_gb=(await included_by_plan(session, sub)).gb,
    )


async def ceiling_bytes_for_profile(session: AsyncSession, profile: ResellerProfile) -> int | None:
    """The shop's ceiling in bytes; None when it has none (no subscription, or unlimited).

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
    live = 0
    if not await limits_are_pending(session, uname):
        try:
            live = (await read_live_limits(pasarguard.get_pg(), uname)).volume_bytes
        except PgCapacityUnreadable:
            logger.info("ceiling of shop %s is the recorded one: the panel did not answer", profile.user_id)
    if live > 0:
        return live + (await shares_passed_on(session, uname)).gb * int(GB)
    total_gb = await recorded_ceiling_gb(session, sub)
    return total_gb * int(GB) if total_gb > 0 else None


async def _gated_ceiling(session: AsyncSession, shop_id: int, *, lock: bool) -> int | None:
    """The ceiling when the gate applies to this shop, else None."""
    if lock:
        profile = await lock_reseller_profile(session, shop_id)
    else:
        profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == int(shop_id)))
    if profile is None or is_payg(profile) or bool(profile.allow_volume_oversell):
        return None
    return await ceiling_bytes_for_profile(session, profile)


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
    return await _gated_ceiling(session, int(shop_id), lock=False) is not None


async def gated_ceiling_locked(session: AsyncSession, shop_id: int) -> int | None:
    """Lock the shop profile for the caller's transaction and return its ceiling when gated."""
    return await _gated_ceiling(session, int(shop_id), lock=True)


async def sum_service_bytes(session: AsyncSession, shop_id: int) -> int:
    """SQL aggregate of positive limits of the shop's non-cancelled services."""
    total = await session.scalar(
        select(func.coalesce(func.sum(UserService.quota_data_limit_bytes), 0)).where(
            UserService.shop_id == int(shop_id),
            UserService.is_cancelled.is_(False),
            UserService.quota_data_limit_bytes > 0,
        )
    )
    return int(total or 0)


async def sum_active_holds(session: AsyncSession, shop_id: int) -> int:
    total = await session.scalar(
        select(func.coalesce(func.sum(VolumeHold.bytes), 0)).where(
            VolumeHold.shop_id == int(shop_id), VolumeHold.expires_at > _utcnow()
        )
    )
    return int(total or 0)


async def sum_external_bytes(session: AsyncSession, shop_id: int) -> int:
    """Last counted volume of the shop's panel users that have no local service row."""
    total = await session.scalar(
        select(ResellerProfile.external_allocated_bytes).where(ResellerProfile.user_id == int(shop_id))
    )
    return int(total or 0)


def child_ceilings_query(parent_shop_ids: list[int]) -> Select[Any]:
    """``(parent_shop_id, child_shop_id, child_ceiling_gb)`` of the level-2 children in any status.

    A disabled child with a share still counts: its customers stay connected and use the volume it
    sold. One from before shares existed counts only while it is active, as it always did.

    A child's ceiling is its own subscription total; a child without one (or with 0) is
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
    total_gb = effective_base + func.coalesce(PgAdminSubscription.extra_gb_purchased, 0)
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
            or_(child.status == STATUS_ACTIVE, child_profile.shares_parent_package.is_(True)),
            parent_profile.user_id.in_([int(x) for x in parent_shop_ids]),
        )
    )


async def child_ceiling_gb_by_parent(session: AsyncSession, parent_shop_ids: list[int]) -> dict[int, int]:
    """Sum of capped children's ceilings in GB per parent shop (one query)."""
    totals: dict[int, int] = {}
    for parent_id, _child_id, gb in (await session.execute(child_ceilings_query(parent_shop_ids))).all():
        if int(gb or 0) > 0:
            totals[int(parent_id)] = totals.get(int(parent_id), 0) + int(gb)
    return totals


async def sum_child_ceiling_bytes(session: AsyncSession, shop_id: int) -> int:
    """Volume a level-1 shop has passed on to its active level-2 children."""
    return (await child_ceiling_gb_by_parent(session, [int(shop_id)])).get(int(shop_id), 0) * int(GB)


async def sum_allocated_bytes(session: AsyncSession, shop_id: int) -> int:
    """Everything that counts against the ceiling: services, holds, panel-only users, children."""
    return (
        await sum_service_bytes(session, shop_id)
        + await sum_active_holds(session, shop_id)
        + await sum_external_bytes(session, shop_id)
        + await sum_child_ceiling_bytes(session, shop_id)
    )


async def sum_expired_held_bytes(session: AsyncSession, shop_id: int) -> int:
    """Volume still held by expired (but not cancelled) services."""
    total = await session.scalar(
        select(func.coalesce(func.sum(UserService.quota_data_limit_bytes), 0)).where(
            UserService.shop_id == int(shop_id),
            UserService.is_cancelled.is_(False),
            UserService.quota_data_limit_bytes > 0,
            UserService.quota_expire_at.is_not(None),
            UserService.quota_expire_at < _utcnow(),
        )
    )
    return int(total or 0)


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


async def assert_volume_delta_allowed(
    session: AsyncSession,
    *,
    shop_id: int | None,
    delta_bytes: int | None,
    audience: Audience = "admin",
    allow_unlimited: bool = False,
    lock: bool = False,
) -> None:
    """Check without a hold: before an order is created, or with ``lock`` inside a caller's
    transaction that writes the new limit before it commits.

    ``delta_bytes`` None is an unknown limit and 0 an unlimited service; both are refused while
    the gate applies. Negative deltas (shrink) always pass.
    """
    if shop_id is None:
        return
    if _commits_new_volume(delta_bytes, allow_unlimited=allow_unlimited):
        await assert_shop_may_sell(session, shop_id, audience)
    ceiling = await _gated_ceiling(session, int(shop_id), lock=lock)
    if ceiling is None:
        return
    delta = _intended_delta(delta_bytes, allow_unlimited=allow_unlimited, audience=audience)
    if delta <= 0:
        return
    _assert_fits(await sum_allocated_bytes(session, int(shop_id)) + delta, ceiling, audience)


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

    The shop profile is row-locked before the total is read, so concurrent holds of one
    shop take turns. Re-using
    ``key`` replaces the earlier hold (a retried delivery does not count twice).
    """
    if shop_id is None:
        return None
    sid = int(shop_id)
    if _commits_new_volume(delta_bytes, allow_unlimited=allow_unlimited):
        await assert_shop_may_sell(session, sid, audience)
    ceiling = await _gated_ceiling(session, sid, lock=True)
    if ceiling is None:
        return None
    delta = _intended_delta(delta_bytes, allow_unlimited=allow_unlimited, audience=audience)
    if delta <= 0:
        return None
    now = _utcnow()
    hold_key = key[:96]
    # Savepoint: a refused hold rolls back only itself, never the caller's pending work.
    try:
        async with session.begin_nested():
            await session.execute(
                delete(VolumeHold).where(
                    or_(VolumeHold.hold_key == hold_key, (VolumeHold.shop_id == sid) & (VolumeHold.expires_at <= now))
                )
            )
            session.add(VolumeHold(shop_id=sid, hold_key=hold_key, bytes=delta, expires_at=now + ttl))
            await session.flush()
            _assert_fits(await sum_allocated_bytes(session, sid), ceiling, audience)
    finally:
        # Ends the profile lock either way; a refusal keeps only the caller's own pending work.
        await session.commit()
    return HeldVolume(shop_id=sid, key=hold_key)


async def release_volume_hold(session: AsyncSession, hold: HeldVolume | None) -> None:
    """Drop a hold; the caller commits it together with the service's new limit."""
    if hold is not None:
        await session.execute(delete(VolumeHold).where(VolumeHold.hold_key == hold.key))


async def record_service_limit(session: AsyncSession, *, shop_id: int, pg_user_id: int, data_limit: int) -> bool:
    """Write a limit just set on the panel into the shop's local service row; False if none."""
    result = await session.execute(
        update(UserService)
        .where(
            UserService.shop_id == int(shop_id),
            UserService.pg_user_id == int(pg_user_id),
            UserService.is_cancelled.is_(False),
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
    allocated = await sum_allocated_bytes(session, shop_id)
    expired_held = await sum_expired_held_bytes(session, shop_id)
    unlimited = await list_unlimited_or_unsynced_services(session, shop_id)
    allow = bool(getattr(profile, "allow_volume_oversell", True))
    oversold = (
        (not payg)
        and (not allow)
        and ceiling is not None
        and allocated > ceiling
    )
    return AllocationSnapshot(
        shop_id=int(shop_id),
        allocated_bytes=allocated,
        external_allocated_bytes=int(profile.external_allocated_bytes or 0),
        external_synced_at=profile.external_alloc_synced_at,
        ceiling_bytes=ceiling,
        allow_oversell=allow,
        is_payg=payg,
        expired_held_bytes=expired_held,
        unlimited_services=unlimited,
        is_oversold=oversold,
    )


# Gated shops are few (one per reseller); this bounds one batch of the dashboard and the alerts.
GATED_SHOPS_BATCH = 1000


async def _live_ceilings(
    session: AsyncSession, unames: list[str], admins: Iterable[Mapping[str, Any]]
) -> dict[str, int]:
    """Ceilings the panel shows, for the admins whose limits it has confirmed."""
    wanted = set(unames)
    live = {
        name: limit
        for admin in admins
        if (name := str(admin.get("username") or "")) in wanted and (limit := live_limits_of(admin).volume_bytes) > 0
    }
    if not live:
        return {}
    waiting, shared = await unconfirmed_admins(session, list(live)), await shares_by_parent(session, list(live))
    return {
        name: limit + shared.get(name, NOTHING).gb * int(GB) for name, limit in live.items() if name not in waiting
    }


async def gated_allocations(
    session: AsyncSession, *, limit: int = GATED_SHOPS_BATCH, admins: Iterable[Mapping[str, Any]] = ()
) -> list[tuple[int, int, int]]:
    """``(shop_id, allocated_bytes, ceiling_bytes)`` of every gated shop with a ceiling, in 7 queries.

    ``admins`` are the panel's admins as the caller read them; without them the recorded totals count.
    """
    profiles = (
        await session.execute(
            select(
                ResellerProfile.user_id,
                ResellerProfile.pg_admin_username,
                ResellerProfile.external_allocated_bytes,
                ResellerProfile.plan_id,
            )
            .where(
                ResellerProfile.is_active.is_(True),
                ResellerProfile.allow_volume_oversell.is_(False),
                func.lower(ResellerProfile.billing_mode) != BILLING_MODE_PAYG,
                ResellerProfile.pg_admin_username.is_not(None),
            )
            .order_by(ResellerProfile.user_id)
            .limit(int(limit))
        )
    ).all()
    if not profiles:
        return []
    unames = {str(u).strip() for _, u, _, _ in profiles}
    profile_plan_by_uname = {
        str(uname).strip(): int(plan_id)
        for _, uname, _, plan_id in profiles
        if uname and plan_id
    }
    subs = (
        await session.execute(
            select(
                PgAdminSubscription.pg_username,
                PgAdminSubscription.base_gb,
                PgAdminSubscription.extra_gb_purchased,
                PgAdminSubscription.plan_id,
            ).where(PgAdminSubscription.pg_username.in_(unames))
        )
    ).all()
    plan_ids = {int(pid) for *_, pid in subs if pid} | set(profile_plan_by_uname.values())
    included_by_id: dict[int, int] = {}
    if plan_ids:
        included_by_id = {
            int(pid): max(0, int(included or 0))
            for pid, included in (
                await session.execute(
                    select(ResellerPlan.id, ResellerPlan.included_gb).where(ResellerPlan.id.in_(plan_ids))
                )
            ).all()
        }
    ceiling_by_uname: dict[str, int] = {}
    for uname, base, extra, sub_plan_id in subs:
        plan_id = int(sub_plan_id or 0) or profile_plan_by_uname.get(str(uname).strip(), 0)
        total = subscription_ceiling_gb(
            base_gb=int(base or 0),
            extra_gb=int(extra or 0),
            plan_included_gb=included_by_id.get(int(plan_id), 0) if plan_id else 0,
        )
        if total > 0:
            ceiling_by_uname[str(uname)] = total * int(GB)
    live_ceilings = await _live_ceilings(session, list(unames), admins)
    # Only shops with a subscription are held against a volume.
    ceiling_by_uname.update({str(row[0]): live_ceilings[str(row[0])] for row in subs if str(row[0]) in live_ceilings})
    shop_ids = [int(sid) for sid, _, _, _ in profiles]
    service_sums = dict(
        (
            await session.execute(
                select(UserService.shop_id, func.coalesce(func.sum(UserService.quota_data_limit_bytes), 0))
                .where(
                    UserService.shop_id.in_(shop_ids),
                    UserService.is_cancelled.is_(False),
                    UserService.quota_data_limit_bytes > 0,
                )
                .group_by(UserService.shop_id)
            )
        ).all()
    )
    hold_sums = dict(
        (
            await session.execute(
                select(VolumeHold.shop_id, func.coalesce(func.sum(VolumeHold.bytes), 0))
                .where(VolumeHold.shop_id.in_(shop_ids), VolumeHold.expires_at > _utcnow())
                .group_by(VolumeHold.shop_id)
            )
        ).all()
    )
    child_gb = await child_ceiling_gb_by_parent(session, shop_ids)
    out: list[tuple[int, int, int]] = []
    for sid, uname, external, _plan_id in profiles:
        ceiling = ceiling_by_uname.get(str(uname).strip())
        if ceiling is not None:
            allocated = (
                int(service_sums.get(sid) or 0)
                + int(hold_sums.get(sid) or 0)
                + int(external or 0)
                + child_gb.get(int(sid), 0) * int(GB)
            )
            out.append((int(sid), allocated, ceiling))
    return out


async def list_oversold_shop_ids(
    session: AsyncSession, *, limit: int = GATED_SHOPS_BATCH, admins: Iterable[Mapping[str, Any]] = ()
) -> list[int]:
    """Gated shops whose allocation already exceeds their ceiling (Owner dashboard)."""
    rows = await gated_allocations(session, limit=limit, admins=admins)
    return [sid for sid, allocated, ceiling in rows if allocated > ceiling]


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
OVERSELL_PAYG_MSG = "نمایندهٔ PAYG سقف حجم ندارد"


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
