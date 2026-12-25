"""What the reseller screen shows about a PasarGuard subscription's capacity, and the manual re-sync."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgAdminSubscription, ResellerPlan, ResellerProfile
from app.services.formatting import format_bytes
from app.services.representative_shares import NOTHING, Share, family_total
from app.services.volume_allocation import build_allocation_snapshot, sum_child_ceiling_bytes
from app.services.volume_allocation_cascade import list_uncapped_children
from app.services.volume_allocation_external import external_sync_is_stale, get_external_sync_minutes
from app.services.pg_admin_subscription import (
    PgCapacityUnreadable,
    get_subscription,
    is_current_capacity_plan,
    read_whole_capacity,
)

UNLIMITED = "نامحدود"
NO_SUBSCRIPTION = "اشتراک پاسارگارد برای این نماینده یافت نشد"
NOT_CURRENT_CAPACITY = "همگام‌سازی فقط برای نمایندگانی است که با پلن «ظرفیت فعلی» اعطا شده‌اند"
NO_PG_ADMIN = "ادمین پاسارگارد برای این نماینده تنظیم نشده است"
BYTES_PER_GB = 1024**3


@dataclass(frozen=True, slots=True)
class LiveCapacity:
    gb: int
    users: int


def live_capacity_from_overview(
    overview: dict[str, Any] | None, passed_on: Share = NOTHING
) -> LiveCapacity | None:
    """Live limits out of the reseller PasarGuard overview, or ``None`` when it was not readable.

    ``passed_on`` is what sits on the sub-representatives' own admins; it is part of the same capacity.
    """
    if not overview or not overview.get("ready"):
        return None
    traffic_limit = int((overview.get("traffic") or {}).get("limit") or 0)
    users_limit = int((overview.get("users") or {}).get("limit") or 0)
    live = Share(gb=math.ceil(traffic_limit / BYTES_PER_GB) if traffic_limit > 0 else 0, users=users_limit)
    whole = family_total(live, passed_on)
    return LiveCapacity(gb=whole.gb, users=whole.users)


def _amount(value: int, unit: str) -> str:
    return f"{value} {unit}" if value > 0 else UNLIMITED


def build_capacity_view(
    sub: PgAdminSubscription,
    *,
    current_capacity: bool,
    live: LiveCapacity | None,
    allocation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The capacity as text («نامحدود» for zero): live totals, sold extras, and how the record differs."""
    base_gb, base_users = int(sub.base_gb or 0), int(sub.base_users or 0)
    extra_gb, extra_users = int(sub.extra_gb_purchased or 0), int(sub.extra_users_purchased or 0)
    total_gb, total_users = base_gb + extra_gb, base_users + extra_users
    if live is not None:
        # Zero is "no limit read there": the recorded one is what the shop is held to.
        shown_gb, shown_users = live.gb or total_gb, live.users or total_users
    else:
        shown_gb, shown_users = total_gb, total_users
    differs = bool(current_capacity and live is not None and (live.gb != total_gb or live.users != total_users))
    view: dict[str, Any] = {
        "total_gb_text": _amount(shown_gb, "گیگ"),
        "extra_gb_text": f"{extra_gb} گیگ",
        "total_users_text": _amount(shown_users, "کاربر"),
        "extra_users_text": f"{extra_users} کاربر",
        "live_gb_text": _amount(live.gb, "گیگ") if live is not None else "خوانده نشد",
        "live_users_text": _amount(live.users, "کاربر") if live is not None else "خوانده نشد",
        "live_known": live is not None,
        "differs": differs,
        "can_sync": bool(current_capacity),
    }
    if allocation:
        view.update(allocation)
    return view


async def allocation_view_for_shop(
    session: AsyncSession, shop_id: int
) -> dict[str, Any]:
    """Allocation / ceiling block for the reseller capacity page."""
    snap = await build_allocation_snapshot(session, int(shop_id))
    if snap is None:
        return {}
    gated = not snap.is_payg and not snap.allow_oversell and snap.ceiling_bytes is not None
    period = await get_external_sync_minutes(session)
    ceiling_text = (
        format_bytes(snap.ceiling_bytes) if snap.ceiling_bytes is not None else "نامشخص"
    )
    return {
        "alloc_bytes_text": format_bytes(snap.allocated_bytes),
        "alloc_ceiling_text": ceiling_text,
        "alloc_ratio_text": f"{format_bytes(snap.allocated_bytes)} / {ceiling_text}",
        "alloc_expired_held_text": format_bytes(snap.expired_held_bytes),
        "alloc_unlimited": snap.unlimited_services,
        "alloc_is_oversold": snap.is_oversold,
        "alloc_allow_oversell": snap.allow_oversell,
        "alloc_is_payg": snap.is_payg,
        "alloc_external_text": format_bytes(snap.external_allocated_bytes),
        "alloc_external_stale": gated and external_sync_is_stale(snap.external_synced_at, period_minutes=period),
        "alloc_children_text": format_bytes(await sum_child_ceiling_bytes(session, int(shop_id))),
        "alloc_uncapped_children": await list_uncapped_children(session, int(shop_id)),
    }


async def sync_reseller_capacity(session: AsyncSession, profile: ResellerProfile) -> tuple[int, int]:
    """Set the recorded base capacity of a «ظرفیت فعلی» reseller from the admin's live limits.

    Live limits already include purchased extras, so base is stored as live minus extras and the
    extras themselves are kept. Raises ``ValueError`` (safe Persian text) when there is nothing to
    sync or the panel cannot be read; nothing is written to the panel.
    """
    username = (profile.pg_admin_username or "").strip()
    if not username:
        raise ValueError(NO_PG_ADMIN)
    sub = await get_subscription(session, username)
    if sub is None:
        raise ValueError(NO_SUBSCRIPTION)
    plan = await session.get(ResellerPlan, int(sub.plan_id)) if sub.plan_id else None
    if not is_current_capacity_plan(plan):
        raise ValueError(NOT_CURRENT_CAPACITY)
    try:
        gb, users = await read_whole_capacity(session, username)
    except PgCapacityUnreadable:
        await session.rollback()
        raise
    # Live already includes purchased extras; keep extras and store only the residual as base.
    extra_gb = max(0, int(sub.extra_gb_purchased or 0))
    extra_users = max(0, int(sub.extra_users_purchased or 0))
    sub.base_gb = max(0, int(gb) - extra_gb)
    sub.base_users = max(0, int(users) - extra_users)
    await session.commit()
    return gb, users
