"""Shared PG-admin subscription: time expiry, capacity extras, renew invoice.

Clock is keyed by PasarGuard username so reseller and pg_staff share one period.
PAYG profiles are skipped (no time gate). Mid-period add-ons do not extend expires_at.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    BotUser,
    OrgPrincipal,
    PgAdminSubscription,
    PgStaffAccess,
    ResellerPlan,
    ResellerProfile,
)
from app.services.billing import BILLING_MODE_PAYG, GB, is_payg
from app.services.db_safe import rollback_quiet
from app.services.account_hold_guard import defer_shop_reenable_to_hold
from app.services.account_holds import sync_shop_bots
from app.services.shop_access_cut import (
    PanelUsersUnreadable,
    bring_users_back,
    dump_id_list,
    parse_id_list,
    switch_user,
    users_to_cut,
)
from app.services.shop_ended import STATUS_ACTIVE, STATUS_EXPIRED, STATUS_REVOKED
from app.services.formatting import format_toman
from app.services.hand_added import (
    NONE_ADDED,
    HandAdded,
    LiveLimits,
    PgCapacityUnreadable,
    hand_added_among,
    hand_added_in,
    included_by_plan,
    limits_with,
    read_hand_added,
    read_live_limits,
    with_added,
)
from app.services.org_principals import DEPTH_TWO
from app.services.package_changes import WAY_FRESH, WAY_RENEWAL, ScheduledTerms, record_change, undo_change
from app.services.paid_order_mark import mark_order_applied, unmark_order_applied
from app.services.period_refills import forget_refill, queue_refill, refill
from app.services.prepaid_carry import prepaid_volume, take_prepaid_volume
from app.services.renewal_carry import plan_carries_unused
from app.services.representative_limits import limits_payload, push_family_limits
from app.services.representative_shares import (
    KEPT_BY_PARENT,
    NOTHING,
    Share,
    assert_total_covers_shares,
    child_admins_of,
    family_admins,
    family_total,
    limits_are_pending,
    mark_limits_changed,
    parent_admin_of,
    shares_passed_on,
    total_of,
)
from app.services.unused_volume import read_unused_gb
from app.services.volume_allocation import is_hard_panel_rejection
from app.services.volume_allocation_cascade import assert_child_growth_fits, assert_parent_has_room, parent_shop_of
from app.services.volume_count import forget_recent_count

logger = logging.getLogger(__name__)


OWNER_BUDGET_UNREADABLE = "سقف ظرفیت ادمین اصلی خوانده نشد؛ کمی بعد دوباره تلاش کنید"

PLAN_KIND_SUBSCRIPTION = "subscription"
PLAN_KIND_CURRENT_CAPACITY = "current_capacity"
PLAN_KIND_ADDON_VOLUME = "addon_volume"
PLAN_KIND_ADDON_USERS = "addon_users"

# Clock-bearing kinds (time expiry / renew). Addons are mid-period packs only.
_CLOCK_PLAN_KINDS = frozenset({PLAN_KIND_SUBSCRIPTION, PLAN_KIND_CURRENT_CAPACITY})

RENEW_MODE_FIXED = "fixed"
RENEW_MODE_FROM_CAPACITY = "from_capacity"


def resolve_renew_pricing_mode(plan: ResellerPlan | None) -> str:
    """Effective renew mode. Buy-extra plans always bill from capacity (anti-abuse)."""
    if plan is not None and bool(getattr(plan, "allow_buy_extra", False)):
        return RENEW_MODE_FROM_CAPACITY
    mode = str(getattr(plan, "renew_pricing_mode", None) or RENEW_MODE_FIXED).strip().lower()
    if mode != RENEW_MODE_FROM_CAPACITY:
        return RENEW_MODE_FIXED
    return mode

WARN_DAYS_BEFORE = 3


def normalize_pg_username(username: str | None) -> str:
    return (username or "").strip()


def plan_kind_of(plan: ResellerPlan | None) -> str:
    if plan is None:
        return PLAN_KIND_SUBSCRIPTION
    kind = str(getattr(plan, "plan_kind", None) or PLAN_KIND_SUBSCRIPTION).strip().lower()
    if kind in {
        PLAN_KIND_SUBSCRIPTION,
        PLAN_KIND_CURRENT_CAPACITY,
        PLAN_KIND_ADDON_VOLUME,
        PLAN_KIND_ADDON_USERS,
    }:
        return kind
    return PLAN_KIND_SUBSCRIPTION


def is_subscription_plan(plan: ResellerPlan | None) -> bool:
    """True for clock-bearing packages (standard subscription + current_capacity)."""
    return plan_kind_of(plan) in _CLOCK_PLAN_KINDS


def is_current_capacity_plan(plan: ResellerPlan | None) -> bool:
    return plan_kind_of(plan) == PLAN_KIND_CURRENT_CAPACITY


def is_addon_plan(plan: ResellerPlan | None) -> bool:
    return plan_kind_of(plan) in {PLAN_KIND_ADDON_VOLUME, PLAN_KIND_ADDON_USERS}


async def read_live_pg_admin_capacity(pg_username: str) -> tuple[int, int]:
    """Read the admin's live data limit and max users as ``(gb, users)``.

    ``0`` means unlimited on that axis. A limit that cannot be read raises
    ``PgCapacityUnreadable`` instead of looking like «unlimited», and a limit below one gigabyte
    rounds up so it never turns into «unlimited».
    """
    from app.services.pasarguard import get_pg

    live = await read_live_limits(get_pg(), normalize_pg_username(pg_username))
    return -(-live.volume_bytes // GB), live.users


def _total_gb(sub: PgAdminSubscription | None) -> int:
    return int(sub.base_gb or 0) + sub.added_gb if sub is not None else 0


def _total_users(sub: PgAdminSubscription | None) -> int:
    return int(sub.base_users or 0) + int(sub.extra_users_purchased or 0) if sub is not None else 0


LIMITS_NOT_CONFIRMED = "سقف تازهٔ این نماینده هنوز در پاسارگارد تأیید نشده است؛ چند دقیقه بعد دوباره تلاش کنید"


async def read_whole_capacity(session: AsyncSession, pg_username: str) -> tuple[int, int]:
    """The admin's live limits plus what it passed on to its sub-representatives, as ``(gb, users)``.

    While the panel has not confirmed a new split the sum would count a share twice, so it is refused.
    """
    if await limits_are_pending(session, pg_username):
        raise PgCapacityUnreadable(LIMITS_NOT_CONFIRMED)
    live = Share(*await read_live_pg_admin_capacity(pg_username))
    whole = family_total(live, await shares_passed_on(session, pg_username))
    return whole.gb, whole.users


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


async def get_subscription(
    session: AsyncSession, pg_username: str
) -> PgAdminSubscription | None:
    uname = normalize_pg_username(pg_username)
    if not uname:
        return None
    result = await session.execute(
        select(PgAdminSubscription).where(PgAdminSubscription.pg_username == uname)
    )
    return result.scalar_one_or_none()


async def profile_plan_id_for_admin(session: AsyncSession, pg_username: str) -> int | None:
    """``ResellerProfile.plan_id`` for this panel admin, if any shop profile points at them."""
    uname = normalize_pg_username(pg_username)
    if not uname:
        return None
    plan_id = await session.scalar(
        select(ResellerProfile.plan_id)
        .where(
            ResellerProfile.pg_admin_username == uname,
            ResellerProfile.plan_id.is_not(None),
        )
        .order_by(ResellerProfile.id)
        .limit(1)
    )
    return int(plan_id) if plan_id else None


async def resolve_subscription_plan_id(
    session: AsyncSession, sub: PgAdminSubscription
) -> int | None:
    """Subscription plan first; if the row never got one, the linked shop profile's plan."""
    if sub.plan_id:
        return int(sub.plan_id)
    return await profile_plan_id_for_admin(session, sub.pg_username)


async def get_or_create_subscription(
    session: AsyncSession, pg_username: str
) -> PgAdminSubscription:
    uname = normalize_pg_username(pg_username)
    if not uname:
        raise ValueError("نام ادمین پاسارگارد نامعتبر است")
    sub = await get_subscription(session, uname)
    if sub:
        return sub
    # New rows inherit the shop profile's plan so ceiling fallbacks and renewals have a plan_id.
    sub = PgAdminSubscription(
        pg_username=uname,
        access_status=STATUS_ACTIVE,
        plan_id=await profile_plan_id_for_admin(session, uname),
    )
    session.add(sub)
    await session.flush()
    return sub


def renew_base_amount(plan: ResellerPlan | None) -> int:
    if plan is None:
        return 0
    renew = int(getattr(plan, "renew_price", 0) or 0)
    if renew > 0:
        return renew
    return max(0, int(getattr(plan, "price", 0) or 0))


def plan_carries_remaining_period(plan: ResellerPlan | None) -> bool:
    """Whether renew extends from a future expiry (default yes)."""
    if plan is None:
        return True
    return bool(getattr(plan, "carry_remaining_period", True))


EXTRA_GB = "gb"
EXTRA_USERS = "users"
EXTRA_KINDS = (EXTRA_GB, EXTRA_USERS)


def plan_keeps_extra(plan: ResellerPlan | None, kind: str) -> bool:
    """Whether purchased extra GB (``gb``) or user slots (``users``) survive renew (default yes).

    A package that only has the old combined ``keep_extras_on_renew`` uses it for both.
    """
    if kind not in EXTRA_KINDS:
        raise ValueError("نوع ظرفیت اضافه نامعتبر است")
    if plan is None:
        return True
    value = getattr(plan, f"keep_extra_{kind}_on_renew", None)
    if value is None:
        value = getattr(plan, "keep_extras_on_renew", True)
    return bool(True if value is None else value)


def lifts_limit(plan: ResellerPlan | None, kind: str) -> bool:
    """Whether the package sells this kind without a limit (0), so moving to it removes the old one."""
    if plan is None or is_current_capacity_plan(plan):
        return False
    return int(getattr(plan, f"included_{kind}", 0) or 0) <= 0


def set_plan_keeps_extra(plan: ResellerPlan, kind: str, keep: bool) -> None:
    """Set one kind's «keep on renew» switch.

    For one release the combined ``keep_extras_on_renew`` stays true only when both kinds are
    kept, so a rollback to code that reads it never keeps a kind the admin switched off.
    """
    if kind not in EXTRA_KINDS:
        raise ValueError("نوع ظرفیت اضافه نامعتبر است")
    setattr(plan, f"keep_extra_{kind}_on_renew", bool(keep))
    plan.keep_extras_on_renew = all(plan_keeps_extra(plan, k) for k in EXTRA_KINDS)


def set_plan_keeps_extras_from_form(plan: ResellerPlan, form: Any) -> None:
    for kind in EXTRA_KINDS:
        set_plan_keeps_extra(plan, kind, bool(form.get(f"keep_extra_{kind}_on_renew")))


def compute_renew_invoice(
    plan: ResellerPlan | None,
    sub: PgAdminSubscription | None,
    *,
    moving: bool = False,
) -> dict[str, Any]:
    """Server-side renew quote. Never trust client amounts.

    Mode ``from_capacity``:
      base + extra_gb × extra_gb_price + extra_users × extra_user_price
    Mode ``fixed`` (default): renew_price or plan.price

    If ``allow_buy_extra`` is on, mode is forced to ``from_capacity`` so renew
    cannot undercharge after capacity purchases.

    Extras the package does not keep (``keep_extra_gb_on_renew`` / ``keep_extra_users_on_renew``
    off) are not billed, because renew clears them before the next period starts. Neither are extras
    of a kind the package being moved to does not limit.
    """
    base = renew_base_amount(plan)
    keep_gb = plan_keeps_extra(plan, EXTRA_GB)
    keep_users = plan_keeps_extra(plan, EXTRA_USERS)
    raw_extra_gb = int(getattr(sub, "extra_gb_purchased", 0) or 0) if sub else 0
    raw_extra_users = int(getattr(sub, "extra_users_purchased", 0) or 0) if sub else 0
    if moving and lifts_limit(plan, EXTRA_GB):
        raw_extra_gb = 0
    if moving and lifts_limit(plan, EXTRA_USERS):
        raw_extra_users = 0
    extra_gb = raw_extra_gb if keep_gb else 0
    extra_users = raw_extra_users if keep_users else 0
    gb_unit = max(0, int(getattr(plan, "extra_gb_price", 0) or 0)) if plan else 0
    user_unit = max(0, int(getattr(plan, "extra_user_price", 0) or 0)) if plan else 0
    mode = resolve_renew_pricing_mode(plan)
    extras_gb_amount = extra_gb * gb_unit if mode == RENEW_MODE_FROM_CAPACITY else 0
    extras_users_amount = extra_users * user_unit if mode == RENEW_MODE_FROM_CAPACITY else 0
    total = base + extras_gb_amount + extras_users_amount
    return {
        "mode": mode,
        "base": base,
        "extra_gb": extra_gb,
        "extra_users": extra_users,
        "extra_gb_unit": gb_unit,
        "extra_user_unit": user_unit,
        "extras_gb_amount": extras_gb_amount,
        "extras_users_amount": extras_users_amount,
        "total": max(0, int(total)),
        "base_gb": int(getattr(sub, "base_gb", 0) or 0) if sub else 0,
        "base_users": int(getattr(sub, "base_users", 0) or 0) if sub else 0,
        "total_gb": (int(getattr(sub, "base_gb", 0) or 0) + extra_gb) if sub else extra_gb,
        "total_users": (int(getattr(sub, "base_users", 0) or 0) + extra_users)
        if sub
        else extra_users,
        "expires_at": getattr(sub, "expires_at", None) if sub else None,
        "access_status": getattr(sub, "access_status", None) if sub else None,
        "duration_days": max(0, int(getattr(plan, "duration_days", 0) or 0)) if plan else 0,
        "carry_remaining_period": plan_carries_remaining_period(plan),
        "keep_extra_gb_on_renew": keep_gb,
        "keep_extra_users_on_renew": keep_users,
        "cleared_extra_gb": 0 if keep_gb else raw_extra_gb,
        "cleared_extra_users": 0 if keep_users else raw_extra_users,
    }


def format_renew_invoice_html(invoice: dict[str, Any], *, currency: str = "تومان") -> str:
    lines = [
        f"مبلغ پایه تمدید: <b>{format_toman(int(invoice.get('base') or 0), currency)}</b>",
    ]
    if invoice.get("mode") == RENEW_MODE_FROM_CAPACITY:
        eg = int(invoice.get("extra_gb") or 0)
        eu = int(invoice.get("extra_users") or 0)
        if eg > 0:
            lines.append(
                f"حجم اضافه ({eg} گیگ): <b>"
                f"{format_toman(int(invoice.get('extras_gb_amount') or 0), currency)}</b>"
            )
        if eu > 0:
            lines.append(
                f"کاربر اضافه ({eu}): <b>"
                f"{format_toman(int(invoice.get('extras_users_amount') or 0), currency)}</b>"
            )
        lines.append(
            f"ظرفیت فعلی: <b>{int(invoice.get('total_users') or 0)}</b> کاربر · "
            f"<b>{int(invoice.get('total_gb') or 0)}</b> گیگ"
        )
    days = int(invoice.get("duration_days") or 0)
    if days > 0:
        lines.append(f"مدت دوره: <b>{days}</b> روز")
    lines.append(f"جمع قابل پرداخت: <b>{format_toman(int(invoice.get('total') or 0), currency)}</b>")
    return "\n".join(lines)


def plan_admin_limits(plan: ResellerPlan, *, current_overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Panel admin fields for a package's volume and user cap; empty when the package sets none.

    PasarGuard replaces ``permission_overrides`` as a whole, so the admin's other override keys
    (for example a per-user device cap) are carried over.
    """
    return limits_payload(
        int(getattr(plan, "included_gb", 0) or 0) * int(GB), int(getattr(plan, "included_users", 0) or 0),
        {k: v for k, v in (current_overrides or {}).items() if v is not None},
    )


async def _apply_pg_capacity(
    pg, username: str, limits: LiveLimits, *, lifted: frozenset[str] = frozenset()
) -> None:
    """Set the admin's data limit and user cap.

    0 leaves that limit as it is, unless its kind is in ``lifted``: then the limit is removed.
    """
    uname = normalize_pg_username(username)
    if not uname:
        return
    overrides: dict[str, Any] = {}
    lift_users = EXTRA_USERS in lifted and limits.users <= 0
    if limits.users > 0 or lift_users:
        admin = await pg.get_admin(uname)
        if isinstance(admin, dict) and isinstance(admin.get("permission_overrides"), dict):
            overrides = {k: v for k, v in admin["permission_overrides"].items() if v is not None}
    payload = limits_payload(limits.volume_bytes, limits.users, overrides, clear_users=lift_users)
    if EXTRA_GB in lifted and limits.volume_bytes <= 0:
        payload["data_limit"] = 0
    if payload:
        await pg.modify_admin(uname, payload)


async def assert_new_admin_fits_owner_budget(session: AsyncSession, plan: ResellerPlan, pg_username: str) -> None:
    """Refuse a package for a panel admin about to be created when the owner's panel budget is full."""
    if not is_subscription_plan(plan) or is_current_capacity_plan(plan):
        return
    await _assert_owner_capacity_budget(
        session,
        target_pg_username=pg_username,
        next_total_gb=max(0, int(getattr(plan, "included_gb", 0) or 0)),
        next_total_users=max(0, int(getattr(plan, "included_users", 0) or 0)),
        previous_total_gb=0,
        previous_total_users=0,
    )


def _sub_shop_principal(pg_username: Any) -> Any:
    """Level-2 shop principal for a panel admin name (a value or a column); its volume is inside the parent's."""
    return (
        select(OrgPrincipal.id)
        .join(ResellerProfile, ResellerProfile.id == OrgPrincipal.reseller_profile_id)
        .where(OrgPrincipal.depth == DEPTH_TWO, ResellerProfile.pg_admin_username == pg_username)
    )


async def _sold_capacity_of_others(session: AsyncSession, *, owner_username: str, target: str) -> tuple[int, int]:
    """GB and user slots every other panel admin has: what was sold, and what was added by hand.

    Sub-shops are left out because their parent's own total already covers them.
    """
    rows = await session.execute(
        select(
            PgAdminSubscription.pg_username, PgAdminSubscription.base_gb, PgAdminSubscription.added_gb,
            PgAdminSubscription.base_users, PgAdminSubscription.extra_users_purchased,
        ).where(
            PgAdminSubscription.access_status == STATUS_ACTIVE,
            PgAdminSubscription.pg_username.not_in([owner_username, target]),
            ~_sub_shop_principal(PgAdminSubscription.pg_username).exists(),
        )
    )
    recorded = {
        str(name): Share(
            gb=max(0, int(base_gb or 0) + int(extra_gb or 0)), users=max(0, int(base_users or 0) + int(extra_users or 0))
        )
        for name, base_gb, extra_gb, base_users, extra_users in rows
    }
    added = await _added_by_hand_to(session, recorded)
    return (
        sum(total.gb for total in recorded.values()) + added.gb,
        sum(total.users for total in recorded.values()) + added.users,
    )


async def _added_by_hand_to(session: AsyncSession, recorded: dict[str, Share]) -> Share:
    from app.services.pasarguard import get_pg

    if not recorded:
        return NOTHING
    try:
        admins = await get_pg().get_admins()
    except Exception:
        logger.warning("owner capacity budget: the other admins are counted as recorded", exc_info=True)
        return NOTHING
    return await hand_added_among(session, recorded, admins)


async def _is_sub_shop_admin(session: AsyncSession, pg_username: str) -> bool:
    if not pg_username:
        return False
    return await session.scalar(_sub_shop_principal(pg_username).limit(1)) is not None


async def _assert_owner_capacity_budget(
    session: AsyncSession,
    *,
    target_pg_username: str,
    next_total_gb: int,
    next_total_users: int,
    previous_total_gb: int,
    previous_total_users: int,
) -> None:
    """Do not oversell child-admin capacity beyond the installer's live PG budget.

    ``previous_total_*`` must be the caller's pre-change totals (before any flush). Growth
    detection must not re-read the row after ``record_unit_extra`` has already written the
    new extras — that would treat growth as "same capacity" and skip the fail-closed path.

    Only growth is checked, per axis: same-or-smaller totals (a typical renew, an admin cut)
    always proceed, even when the panel is unreadable or the budget is already overdrawn.
    """
    from app.config import get_settings
    from app.services.pg_quota import _as_int, merge_role_limits

    owner_username = normalize_pg_username(getattr(get_settings(), "pg_username", None))
    if not owner_username or normalize_pg_username(target_pg_username) == owner_username:
        return

    from app.services.pasarguard import get_pg

    gb_grows = int(next_total_gb) > int(previous_total_gb)
    users_grow = int(next_total_users) > int(previous_total_users)
    if not (gb_grows or users_grow):
        return

    try:
        admin = await get_pg().get_admin(owner_username)
    except Exception as exc:
        logger.warning(
            "owner capacity budget: install admin unreadable (%s)", owner_username, exc_info=True,
        )
        raise ValueError(OWNER_BUDGET_UNREADABLE) from exc
    if not isinstance(admin, dict) or not admin:
        raise ValueError(OWNER_BUDGET_UNREADABLE)
    role = admin.get("role") if isinstance(admin.get("role"), dict) else None
    limits = merge_role_limits(admin, role)
    owner_gb_limit_bytes = max(
        0, _as_int(limits.get("data_limit")) or _as_int(admin.get("data_limit")) or 0
    )
    owner_gb_limit = int(owner_gb_limit_bytes / GB) if owner_gb_limit_bytes > 0 else 0
    owner_user_limit = max(
        0, _as_int(limits.get("max_users")) or _as_int(admin.get("max_users")) or 0
    )

    target = normalize_pg_username(target_pg_username)
    sold_gb, sold_users = await _sold_capacity_of_others(session, owner_username=owner_username, target=target)
    # A sub-shop's volume and users are carved out of its parent's total, which is already counted.
    if not await _is_sub_shop_admin(session, target):
        sold_gb += max(0, int(next_total_gb))
        sold_users += max(0, int(next_total_users))

    if gb_grows and owner_gb_limit > 0 and sold_gb > owner_gb_limit:
        raise ValueError(
            f"ظرفیت فروخته‌شده نمایندگی از سقف حجم ادمین اصلی بیشتر می‌شود ({sold_gb} از {owner_gb_limit} گیگ)"
        )
    if users_grow and owner_user_limit > 0 and sold_users > owner_user_limit:
        raise ValueError(
            f"ظرفیت فروخته‌شده نمایندگی از سقف کاربر ادمین اصلی بیشتر می‌شود ({sold_users} از {owner_user_limit})"
        )


async def sync_pg_capacity_from_sub(
    session: AsyncSession, sub: PgAdminSubscription, *, lifted: frozenset[str] = frozenset(),
    added: HandAdded = NONE_ADDED,
) -> None:
    """Write the recorded limits, and what was ``added`` to them by hand, to the panel."""
    from app.services.pasarguard import get_pg

    # Sub-representatives have their share on their own admins, so this admin gets only the rest.
    limits = limits_with(total_of(sub), await shares_passed_on(session, sub.pg_username), added)
    try:
        await _apply_pg_capacity(get_pg(), sub.pg_username, limits, lifted=lifted)
    except Exception:
        logger.exception("sync PG capacity failed admin=%s", sub.pg_username)
        raise


def _limits_lifted_by_change(sub: PgAdminSubscription, plan: ResellerPlan) -> frozenset[str]:
    """Limits an earlier package set that the owner's change to another package removes.

    An admin that never had a recorded limit of the kind keeps whatever the panel says.
    """
    if not sub.plan_id or int(sub.plan_id) == int(plan.id):
        return frozenset()
    recorded = {EXTRA_GB: _total_gb(sub), EXTRA_USERS: _total_users(sub)}
    return frozenset(kind for kind in EXTRA_KINDS if recorded[kind] > 0 and lifts_limit(plan, kind))


async def start_or_refresh_subscription(
    session: AsyncSession,
    *,
    pg_username: str,
    plan: ResellerPlan,
    reset_extras: bool = False,
    apply_pg_limits: bool = True,
) -> PgAdminSubscription:
    """Bind/refresh subscription from a clock-bearing plan (not addons).

    ``current_capacity`` snapshots live PG limits into ``base_*`` and never
    overwrites PG with the plan's zero ``included_*`` fields.
    """
    if not is_subscription_plan(plan):
        raise ValueError("این پلن از نوع اشتراک نیست")
    preserve = is_current_capacity_plan(plan)

    async def _resolve_base() -> tuple[int, int]:
        if not preserve:
            return (
                max(0, int(getattr(plan, "included_gb", 0) or 0)),
                max(0, int(getattr(plan, "included_users", 0) or 0)),
            )
        try:
            return await read_whole_capacity(session, pg_username)
        except PgCapacityUnreadable:
            # A refresh may keep what is already recorded; a first grant must not guess.
            existing = await get_subscription(session, pg_username)
            if existing is not None:
                return (
                    max(0, int(existing.base_gb or 0)),
                    max(0, int(existing.base_users or 0)),
                )
            raise

    # PAYG: no time clock (current_capacity is always fixed billing)
    if str(getattr(plan, "billing_mode", "") or "").lower() == "payg" and not preserve:
        sub = await get_or_create_subscription(session, pg_username)
        previous_gb = _total_gb(sub)
        previous_users = _total_users(sub)
        sub.plan_id = int(plan.id)
        sub.access_status = STATUS_ACTIVE
        sub.expires_at = None
        sub.base_gb = max(0, int(getattr(plan, "included_gb", 0) or 0))
        sub.base_users = max(0, int(getattr(plan, "included_users", 0) or 0))
        if reset_extras:
            sub.extra_gb_purchased = 0
            sub.extra_users_purchased = 0
            sub.carried_gb = 0
        sub.period_price = sub.period_paid = None
        sub.started_at = sub.started_at or _utcnow()
        await session.flush()
        await assert_parent_has_room(session, pg_username=sub.pg_username, previous_total_gb=previous_gb)
        if apply_pg_limits and (sub.base_gb or sub.base_users):
            await sync_pg_capacity_from_sub(session, sub)
        return sub

    base_gb, base_users = await _resolve_base()
    sub = await get_or_create_subscription(session, pg_username)
    previous_gb = _total_gb(sub)
    previous_users = _total_users(sub)
    lifted = _limits_lifted_by_change(sub, plan)
    now = _utcnow()
    days = max(0, int(getattr(plan, "duration_days", 0) or 0))
    sub.plan_id = int(plan.id)
    sub.access_status = STATUS_ACTIVE
    sub.started_at = sub.started_at or now
    sub.base_gb = base_gb
    sub.base_users = base_users
    # What the first period cost is decided by whoever sold it, not here.
    sub.period_price, sub.period_paid = renew_base_amount(plan), None
    for kind in EXTRA_KINDS:
        # An extra on top of "unlimited" would become the whole limit.
        if reset_extras or kind in lifted:
            setattr(sub, f"extra_{kind}_purchased", 0)
            if kind == EXTRA_GB:
                sub.carried_gb = 0
    await take_prepaid_volume(session, sub)
    if days > 0:
        sub.expires_at = now + timedelta(days=days)
    else:
        sub.expires_at = None
    sub.expired_at = None
    sub.expiry_disabled_user_ids = None
    sub.warn_sent_at = None
    await session.flush()
    await assert_total_covers_shares(session, sub.pg_username, total_of(sub))
    # A current_capacity grant records what the admin already has; it does not sell anything new.
    if not preserve:
        await assert_parent_has_room(session, pg_username=sub.pg_username, previous_total_gb=previous_gb)
        await _assert_owner_capacity_budget(
            session,
            target_pg_username=sub.pg_username,
            next_total_gb=_total_gb(sub),
            next_total_users=int(sub.base_users or 0) + int(sub.extra_users_purchased or 0),
            previous_total_gb=previous_gb,
            previous_total_users=previous_users,
        )
    # current_capacity: SoT mirrors live PG — sync only when extras need push,
    # never when totals are zero (would clear unlimited / unread limits).
    if apply_pg_limits and (
        sub.added_gb
        or sub.extra_users_purchased
        or (not preserve and (sub.base_gb or sub.base_users))
        or lifted
    ):
        await sync_pg_capacity_from_sub(session, sub, lifted=lifted)
    return sub


async def _set_web_active_for_pg_admin(
    session: AsyncSession, pg_username: str, *, active: bool
) -> None:
    uname = normalize_pg_username(pg_username)
    if not uname:
        return
    await session.execute(
        update(ResellerProfile)
        .where(ResellerProfile.pg_admin_username == uname)
        .values(is_active=active)
        .execution_options(synchronize_session=False)
    )
    await session.execute(
        update(PgStaffAccess)
        .where(PgStaffAccess.pg_username == uname)
        .values(is_active=active)
        .execution_options(synchronize_session=False)
    )


async def _sync_shop_bot(session: AsyncSession, pg_username: str) -> None:
    """Stop or start the shop's own bot after its subscription ended or came back (once committed)."""
    shop_ids = await session.scalars(
        select(ResellerProfile.user_id).where(ResellerProfile.pg_admin_username == normalize_pg_username(pg_username))
    )
    await sync_shop_bots(session, [int(i) for i in shop_ids])


async def _expire_claim_still_held(session: AsyncSession, sub_id: int, claimed_expired_at: datetime) -> bool:
    """True when this expire claim still owns the row (a concurrent renew clears ``expired_at``)."""
    row = (await session.execute(
        select(PgAdminSubscription.access_status, PgAdminSubscription.expired_at)
        .where(PgAdminSubscription.id == int(sub_id))
    )).one_or_none()
    if row is None or row.access_status != STATUS_EXPIRED:
        return False
    return row.expired_at is not None and _as_aware(row.expired_at) == _as_aware(claimed_expired_at)


async def _claim_expiry(session: AsyncSession, sub_id: int, now: datetime) -> bool:
    """Atomically end a due subscription; ``access_pending`` stays on until the panel confirmed the cut."""
    claimed = await session.execute(
        update(PgAdminSubscription)
        .where(
            PgAdminSubscription.id == sub_id,
            PgAdminSubscription.access_status == STATUS_ACTIVE,
            PgAdminSubscription.expires_at.is_not(None),
            PgAdminSubscription.expires_at <= now,
        )
        .values(access_status=STATUS_EXPIRED, expired_at=now, access_pending=True)
        .execution_options(synchronize_session=False)
    )
    return claimed.rowcount == 1


async def _update_held_claim(session: AsyncSession, sub_id: int, claimed_at: datetime, **values: Any) -> bool:
    """Write ``values`` while the expiry still owns the row; a renewal in between keeps its own."""
    result = await session.execute(
        update(PgAdminSubscription)
        .where(
            PgAdminSubscription.id == sub_id,
            PgAdminSubscription.access_status == STATUS_EXPIRED,
            PgAdminSubscription.expired_at == claimed_at,
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return result.rowcount == 1


async def _give_back_after_renewal(
    session: AsyncSession, sub: PgAdminSubscription, cut_ids: list[int], stats: dict[str, int]
) -> None:
    """A renewal won while the cut was running: turn on again what this run turned off."""
    stats["aborted"] = 1
    try:
        await session.refresh(sub)
        await restore_subscription_access(session, sub, commit=False, also_enable_user_ids=cut_ids)
        await session.commit()
    except Exception:
        logger.exception("expire: restore after renew race failed admin=%s", sub.pg_username)
        stats["errors"] += 1


async def _cut_access(
    session: AsyncSession, sub: PgAdminSubscription, claimed_at: datetime, stats: dict[str, int]
) -> None:
    """Turn off the admin and its users on the panel for an expiry this caller claimed.

    Whatever the panel does not confirm leaves ``access_pending`` on, and the scheduler repeats it.
    """
    from app.services.billing_suspend import _set_admin_enabled
    from app.services.pasarguard import get_pg

    sub_id, uname, pg = int(sub.id), normalize_pg_username(sub.pg_username), get_pg()
    cut_ids: list[int] = []

    async def renewed() -> bool:
        if await _expire_claim_still_held(session, sub_id, claimed_at):
            return False
        await _give_back_after_renewal(session, sub, cut_ids, stats)
        return True

    if await renewed():
        return
    if not await _set_admin_enabled(pg, uname, enabled=False):
        stats["errors"] += 1
    if await renewed():
        return
    try:
        owned = await users_to_cut(session, pg, uname)
    except PanelUsersUnreadable:
        logger.warning("expire: users of admin %s unreadable; will retry", uname, exc_info=True)
        stats["errors"] += 1
        return
    # Saved before the first user goes off, so a crash half-way cannot forget who must come back.
    recorded = dump_id_list([*parse_id_list(sub.expiry_disabled_user_ids), *owned])
    await _update_held_claim(session, sub_id, claimed_at, expiry_disabled_user_ids=recorded)
    for uid in owned:
        if await renewed():
            return
        if await switch_user(pg, uid, enabled=False):
            cut_ids.append(uid)
            stats["users_cut"] += 1
        else:
            stats["errors"] += 1
    if await renewed():
        return
    if not stats["errors"]:
        await _update_held_claim(session, sub_id, claimed_at, access_pending=False)


async def expire_subscription(
    session: AsyncSession,
    sub: PgAdminSubscription,
    *,
    commit: bool = True,
) -> dict[str, int]:
    """Disable web + PG admin + cut owned users.

    Claims the due active row atomically (``ACTIVE`` + ``expires_at <= now`` → ``EXPIRED``)
    and commits that claim before any panel call, so a concurrent renew that extends
    ``expires_at`` wins the race. If renew takes the row back mid-panel, expiry aborts and
    restores access instead of leaving a paid period cut.
    """
    stats = {"users_cut": 0, "already": 0, "errors": 0, "skipped": 0, "aborted": 0}
    if sub.access_status == STATUS_REVOKED:
        return stats
    if sub.access_status == STATUS_EXPIRED and sub.expired_at:
        stats["already"] = 1
        await _set_web_active_for_pg_admin(session, sub.pg_username, active=False)
        if commit:
            await session.commit()
        return stats

    if not await _claim_expiry(session, int(sub.id), _utcnow()):
        # Renew extended the clock, or another worker claimed first.
        await session.refresh(sub)
        stats["skipped"] = 1
        if commit:
            await session.commit()
        return stats

    # The shop closes with the claim itself, before any network call (renew reads the same row).
    await _set_web_active_for_pg_admin(session, sub.pg_username, active=False)
    await session.commit()
    await session.refresh(sub)
    if sub.expired_at is None:
        stats["skipped"] = 1
        return stats
    await _sync_shop_bot(session, sub.pg_username)
    await _cut_access(session, sub, sub.expired_at, stats)
    await session.refresh(sub)
    return stats


async def restore_subscription_access(
    session: AsyncSession,
    sub: PgAdminSubscription,
    *,
    commit: bool = False,
    also_enable_user_ids: list[int] | None = None,
) -> dict[str, int]:
    """Re-enable PG admin + previously cut users + web logins.

    ``also_enable_user_ids`` covers users disabled in the current expire pass, which a renewal that
    won in the meantime has already taken off ``expiry_disabled_user_ids``. What the panel does not
    confirm stays listed and ``access_pending`` on, so the scheduler asks again.
    """
    from app.services.billing_suspend import _set_admin_enabled
    from app.services.pasarguard import get_pg

    if sub.access_status == STATUS_REVOKED:
        raise ValueError("این اشتراک لغو شده و با تمدید باز نمی‌شود")

    uname = normalize_pg_username(sub.pg_username)
    pg = get_pg()
    # An owner's hold keeps the shop off; its release turns the admin and the shop back on.
    shop_held = await defer_shop_reenable_to_hold(session, uname, include_shop=True)
    admin_done = shop_held or await _set_admin_enabled(pg, uname, enabled=True)
    restore_ids = {*parse_id_list(sub.expiry_disabled_user_ids), *(also_enable_user_ids or [])}
    restored, failed, _kept = await bring_users_back(session, pg, restore_ids)
    stats = {"users_restored": restored, "errors": len(failed) + int(not admin_done)}

    sub.access_status = STATUS_ACTIVE
    sub.expired_at = None
    sub.expiry_disabled_user_ids = dump_id_list(failed) if failed else None
    sub.access_pending = bool(stats["errors"])
    if not shop_held:
        await _set_web_active_for_pg_admin(session, uname, active=True)
    await session.flush()
    if commit:
        await session.commit()
    return stats


async def finish_pending_access(session: AsyncSession) -> int:
    """Scheduler pass: repeat the panel steps an ended or renewed subscription still waits for."""
    ids = (await session.scalars(
        select(PgAdminSubscription.id).where(PgAdminSubscription.access_pending.is_(True))
        .order_by(PgAdminSubscription.id).limit(EXPIRY_TICK_LIMIT)
    )).all()
    for sub_id in ids:
        sub = await session.get(PgAdminSubscription, int(sub_id), populate_existing=True)
        try:
            if sub.access_status == STATUS_EXPIRED and sub.expired_at is not None:
                await _cut_access(session, sub, sub.expired_at, {"users_cut": 0, "errors": 0, "aborted": 0})
            elif sub.access_status == STATUS_ACTIVE:
                await _finish_return(session, sub)
            else:
                sub.access_pending = False
                await session.commit()
        except Exception:
            logger.exception("subscription access retry failed id=%s", sub_id)
            await rollback_quiet(session)
    return len(ids)


async def _finish_return(session: AsyncSession, sub: PgAdminSubscription) -> None:
    """Repeat the panel side of a renewal's return; the shop switch is left as staff may have set it since."""
    from app.services.billing_suspend import _set_admin_enabled
    from app.services.pasarguard import get_pg

    uname, pg = normalize_pg_username(sub.pg_username), get_pg()
    held = await defer_shop_reenable_to_hold(session, uname, include_shop=False)
    admin_done = held or await _set_admin_enabled(pg, uname, enabled=True)
    _back, failed, _kept = await bring_users_back(session, pg, parse_id_list(sub.expiry_disabled_user_ids))
    sub.expiry_disabled_user_ids = dump_id_list(failed) if failed else None
    sub.access_pending = bool(failed) or not admin_done
    await session.commit()


CAPACITY_CHANGED = "ظرفیت این نماینده همین الان عوض شد؛ صفحه را دوباره باز کنید و تمدید کنید"
RENEW_REFUSED = "پاسارگارد تمدید را نپذیرفت — مبلغ بازگردانده شد و چیزی تغییر نکرد"
RENEW_UNKNOWN_WARNING = (
    "پاسخ پاسارگارد برای اعمال تمدید نرسید. تمدید ثبت شده و خودکار کامل می‌شود؛ دوباره تمدید نکنید. "
    "اگر ظرفیت تا چند دقیقهٔ دیگر درست نشد با پشتیبانی تماس بگیرید."
)
SHARE_IS_NOT_A_PACKAGE = "این زیرمجموعه پلن جدا ندارد و از پلن نمایندهٔ بالادستش استفاده می‌کند؛ سهمش را تغییر دهید"
NO_TIME_RENEWAL = "این پلن زمان ندارد و تمدید معنی ندارد؛ برای افزایش حجم یا کاربر بسته بخرید یا پلن را ارتقا دهید"


def plan_has_time(plan: ResellerPlan | None) -> bool:
    """True when the plan sells a period; only such plans are renewed and refill the admin's volume."""
    return plan is not None and int(getattr(plan, "duration_days", 0) or 0) > 0


@dataclass(slots=True)
class _RenewSnapshot:
    """The subscription fields a renewal rewrites, kept so a refused renewal can put them back."""

    plan_id: int | None
    expires_at: datetime | None
    base_gb: int
    base_users: int
    extra_gb_purchased: int
    extra_users_purchased: int
    last_renewed_at: datetime | None
    warn_sent_at: datetime | None
    access_status: str
    expired_at: datetime | None
    access_pending: bool
    carried_gb: int
    period_price: int | None
    period_paid: int | None
    prepaid_gb: int

    @classmethod
    def of(cls, sub: PgAdminSubscription) -> _RenewSnapshot:
        return cls(
            sub.plan_id,
            sub.expires_at,
            int(sub.base_gb or 0),
            int(sub.base_users or 0),
            int(sub.extra_gb_purchased or 0),
            int(sub.extra_users_purchased or 0),
            sub.last_renewed_at,
            sub.warn_sent_at,
            sub.access_status,
            sub.expired_at,
            bool(sub.access_pending),
            int(sub.carried_gb or 0),
            sub.period_price,
            sub.period_paid,
            int(sub.prepaid_gb or 0),
        )

    def restore(self, sub: PgAdminSubscription) -> None:
        for name, value in asdict(self).items():
            setattr(sub, name, value)


PRICE_ABOVE_AGREED = "قیمت این پلن از مبلغی که پذیرفته بودید بیشتر شده است"


class _RenewRefused(Exception):
    """The panel definitely refused a renewal step, so nothing it sold was applied."""


def _base_and_extra(sub: PgAdminSubscription, plan: ResellerPlan, kind: str, *, moving: bool) -> tuple[int, int]:
    """One kind's recorded base and extra after renewing onto ``plan``.

    A package that sets no limit of this kind keeps what the admin already has when it is renewed
    (a limit from the panel or bought extras), and removes it when the owner moves to it.
    """
    base = int(getattr(sub, f"base_{kind}") or 0)
    extra = int(getattr(sub, f"extra_{kind}_purchased") or 0) if plan_keeps_extra(plan, kind) else 0
    if is_current_capacity_plan(plan):
        return base, extra
    if lifts_limit(plan, kind):
        return (0, 0) if moving else (base, extra)
    return int(getattr(plan, f"included_{kind}")), extra


async def _carried_after_renewal(session: AsyncSession, sub: PgAdminSubscription, plan: ResellerPlan) -> int:
    """Gigabytes the next period gets on top of the package, read before the charge.

    A package without a period does not empty the admin's counter, so there is nothing new to carry.
    """
    if not plan_has_time(plan):
        carried = int(sub.carried_gb or 0)
        return carried if plan_carries_unused(plan) else min(0, carried)
    if not plan_carries_unused(plan):
        return 0
    from app.services.pasarguard import get_pg

    return await read_unused_gb(session, get_pg(), sub)


def _total_after_renewal(sub: PgAdminSubscription, plan: ResellerPlan, *, moving: bool, carried_gb: int = 0) -> Share:
    """The total ``_extend_period`` will leave, so it can be checked before the charge."""
    sold = Share(**{kind: sum(_base_and_extra(sub, plan, kind, moving=moving)) for kind in EXTRA_KINDS})
    return Share(gb=sold.gb + carried_gb if sold.gb > 0 else 0, users=sold.users)


@dataclass(frozen=True, slots=True)
class FreshStart:
    """A new period that begins now and takes nothing along: what the rest of the old one is worth is money."""

    amount: int
    # The amount and the credit together: what the new period counts as paid for.
    worth: int


def _extend_period(
    sub: PgAdminSubscription, plan: ResellerPlan, now: datetime, *, moving: bool = False, carried_gb: int = 0,
    starts_now: bool = False, paid: int = 0,
) -> None:
    days = max(0, int(getattr(plan, "duration_days", 0) or 0))
    if days > 0:
        anchor = _as_aware(sub.expires_at) or now
        if starts_now or (not plan_carries_remaining_period(plan)) or anchor < now:
            anchor = now
        sub.expires_at = anchor + timedelta(days=days)
    else:
        # Moving to an untimed package must not keep a stale clock that the expiry tick can cut.
        sub.expires_at = None
    sub.plan_id = int(plan.id)
    # current_capacity keeps the snapshot of the admin's live limits; its zero included_* never overwrite it.
    for kind in EXTRA_KINDS:
        base, extra = _base_and_extra(sub, plan, kind, moving=moving)
        setattr(sub, f"base_{kind}", base)
        setattr(sub, f"extra_{kind}_purchased", extra)
    # On top of «unlimited» it would become the whole limit.
    sub.carried_gb = carried_gb if int(sub.base_gb or 0) + int(sub.extra_gb_purchased or 0) > 0 else 0
    sub.last_renewed_at = now
    sub.period_price, sub.period_paid = renew_base_amount(plan), max(0, int(paid))
    sub.warn_sent_at = None
    # Paid means active; the panel is reopened right after, and the scheduler repeats what fails there.
    sub.access_pending = sub.access_pending or sub.access_status == STATUS_EXPIRED
    sub.access_status = STATUS_ACTIVE
    sub.expired_at = None


async def _panel_step(name: str, uname: str, step, warnings: list[str]) -> bool:
    """Run one panel call of a renewal: True if done, a refusal aborts it, an unanswered call warns."""
    try:
        await step()
    except Exception as exc:
        if is_hard_panel_rejection(exc):
            logger.warning("renewal step %s refused admin=%s", name, uname, exc_info=True)
            raise _RenewRefused from exc
        logger.error("renewal step %s outcome unknown admin=%s", name, uname, exc_info=True)
        if RENEW_UNKNOWN_WARNING not in warnings:
            warnings.append(RENEW_UNKNOWN_WARNING)
        return False
    return True


def _has_capacity_totals(sub: PgAdminSubscription) -> bool:
    """False when every total is zero (unlimited or unread): pushing then would clear live limits."""
    return any(
        int(value or 0)
        for value in (sub.base_gb, sub.base_users, sub.added_gb, sub.extra_users_purchased)
    )


@dataclass(slots=True)
class _PanelOutcome:
    restored: dict[str, int]
    usage_reset: bool


async def _refill_children(session: AsyncSession, uname: str, warnings: list[str], added: HandAdded) -> None:
    """A new period refills the shares too: they are part of the volume the parent renewed."""
    from app.services.pasarguard import get_pg

    for child in await child_admins_of(session, uname):
        try:
            await refill(session, get_pg(), child, parent_added=added)
        except Exception:
            logger.warning("renewal: refilling sub-representative %s failed; will retry", child, exc_info=True)
            await rollback_quiet(session)
            warnings.append(f"مصرف زیرمجموعهٔ «{child}» هنوز برای دورهٔ تازه صفر نشده است؛ خودکار تکرار می‌شود.")


async def _push_capacity(
    session: AsyncSession, sub: PgAdminSubscription, warnings: list[str], *, lifted: frozenset[str], added: HandAdded,
) -> None:
    if not lifted and not _has_capacity_totals(sub):
        return
    uname = normalize_pg_username(sub.pg_username)
    is_written = await _panel_step(
        "capacity", uname, lambda: sync_pg_capacity_from_sub(session, sub, lifted=lifted, added=added), warnings,
    )
    if not is_written and not lifted and added == NONE_ADDED:
        # The old limit may still be there and would be read as added by hand: the scheduler writes the new one.
        # It knows neither gifts nor a lifted limit, so those are left to the warning.
        await mark_limits_changed(session, uname)


async def _apply_renewal_on_panel(
    session: AsyncSession, sub: PgAdminSubscription, warnings: list[str], *, refills_volume: bool,
    lifted: frozenset[str], added: HandAdded,
) -> _PanelOutcome:
    """Refill the admin's volume (a new period only), push its limits and reopen access.

    A customer's usage is never touched; only the admin's own counter is reset.
    """
    from app.services.pasarguard import get_pg

    uname = normalize_pg_username(sub.pg_username)
    usage_reset = refills_volume and await _panel_step(
        "reset_usage", uname, lambda: refill(session, get_pg(), uname), warnings,
    )
    if refills_volume:
        await _refill_children(session, uname, warnings, added)
    await _push_capacity(session, sub, warnings, lifted=lifted, added=added)
    restored = await restore_subscription_access(session, sub, commit=False)
    if restored["errors"]:
        warnings.append("بازگرداندن دسترسی ادمین یا کاربران کامل انجام نشد؛ خودکار دوباره انجام می‌شود.")
    return _PanelOutcome(restored=restored, usage_reset=usage_reset)


async def _undo_refused_renewal(
    session: AsyncSession,
    sub: PgAdminSubscription,
    snapshot: _RenewSnapshot,
    *,
    payer: BotUser | None,
    amount: int,
) -> None:
    """Put the subscription back and return the money; the generation stays spent so the old page is stale."""
    # Only reads happened since the renewal was committed; a rollback would expire the caller's objects.
    fresh = await session.get(PgAdminSubscription, int(sub.id))
    if fresh is not None:
        snapshot.restore(fresh)
    if payer is not None and amount > 0:
        from app.services.wallet import credit_wallet

        await credit_wallet(session, payer, amount, reason=f"reseller_renew_refund:{sub.pg_username}", commit=False)
    await session.commit()


@dataclass(frozen=True, slots=True)
class PackageBefore:
    """What a shop had before a move, to put back when the panel refuses it."""

    plan_id: int
    kept_children_right: bool | None = False


async def _move_profile_to_plan(
    session: AsyncSession, pg_username: str, plan_id: int, *, kept_children_right: bool | None = False
) -> PackageBefore | None:
    """Point the shop at the package its subscription moved to; returns what it had.

    From here on the new package decides about sub-representatives; ``kept_children_right`` puts the earlier right back.
    """
    profile = await session.scalar(
        select(ResellerProfile).where(ResellerProfile.pg_admin_username == normalize_pg_username(pg_username))
        .order_by(ResellerProfile.id).limit(1)
    )
    if profile is None or is_payg(profile):
        return None
    previous = PackageBefore(int(profile.plan_id), profile.can_create_children) if profile.plan_id else None
    profile.plan_id, profile.can_create_children = int(plan_id), kept_children_right
    return previous


async def put_profile_back(session: AsyncSession, pg_username: str, before: PackageBefore | None) -> None:
    if before is not None:
        await _move_profile_to_plan(
            session, pg_username, before.plan_id, kept_children_right=before.kept_children_right
        )


async def assert_move_fits_owner_budget(session: AsyncSession, sub: PgAdminSubscription, plan: ResellerPlan) -> None:
    """Refuse a larger package the owner's own PasarGuard limit cannot cover, like any other growth."""
    if is_current_capacity_plan(plan):
        return
    before, after = total_of(sub), _total_after_renewal(sub, plan, moving=True, carried_gb=0)
    await _assert_owner_capacity_budget(
        session, target_pg_username=sub.pg_username, next_total_gb=after.gb, next_total_users=after.users,
        previous_total_gb=before.gb, previous_total_users=before.users,
    )


async def _claim_renewal(session: AsyncSession, sub: PgAdminSubscription) -> None:
    """Atomically take the generation the buyer saw; a concurrent or repeated renewal loses."""
    claimed = await session.execute(
        update(PgAdminSubscription)
        .where(
            PgAdminSubscription.id == int(sub.id),
            PgAdminSubscription.renew_generation == int(sub.renew_generation or 0),
            PgAdminSubscription.access_status.in_([STATUS_ACTIVE, STATUS_EXPIRED]),
        )
        .values(renew_generation=PgAdminSubscription.renew_generation + 1)
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:
        raise ValueError("تمدید هم‌زمان در حال انجام است — کمی بعد دوباره تلاش کنید")
    await session.refresh(sub)


def _assert_renewable(sub: PgAdminSubscription, plan: ResellerPlan, *, timed: bool, moving: bool) -> None:
    if not is_subscription_plan(plan):
        raise ValueError("تمدید فقط برای پلن اشتراک است")
    if sub.access_status == STATUS_REVOKED:
        raise ValueError("اشتراک لغو شده است")
    if str(getattr(plan, "billing_mode", "") or "").lower() == "payg":
        raise ValueError("پلن مصرفی تمدید زمانی ندارد")
    if not timed and not moving:
        raise ValueError(NO_TIME_RENEWAL)


async def renew_subscription(
    session: AsyncSession,
    *,
    sub: PgAdminSubscription,
    plan: ResellerPlan,
    payer: BotUser | None,
    charge_wallet: bool = True,
    moving: bool = False,
    collected: int = 0,
    fresh: FreshStart | None = None,
    scheduled: ScheduledTerms | None = None,
    order_id: int | None = None,
) -> dict[str, Any]:
    """Start the plan's next period: extend the time, refill the admin's volume, reopen access.

    Early renewal extends from max(now, expires_at). The amount is recomputed here. The charge
    and the new period are committed before the panel is called. If the panel refuses a step the
    renewal is undone and the money returned; if it does not answer, the renewal stands and the
    result carries a warning (no blind refund). What was added to the limits by hand is kept and not
    priced, so a panel that cannot be read stops the renewal before the charge. The volume the period
    did not use is carried over when the package says so. A customer's usage is never reset. A plan with no
    period cannot be renewed: it changes only through a pack or by moving to it (``moving``), and
    moving to it neither extends the time nor refills the volume. ``collected`` is what the paid
    order ``order_id`` already took for this period. ``fresh`` starts the period now at its own price,
    with no time or volume carried. ``scheduled`` is the choice made for this period; a price above
    what was agreed is refused.
    """
    from app.services.pasarguard import get_pg
    from app.services.wallet import debit_wallet

    timed = plan_has_time(plan)
    _assert_renewable(sub, plan, timed=timed, moving=moving)
    if charge_wallet and payer is None:
        raise ValueError("پرداخت‌کننده مشخص نیست")

    if await parent_admin_of(session, sub.pg_username) is not None:
        raise ValueError(SHARE_IS_NOT_A_PACKAGE)
    if moving:
        await assert_move_fits_owner_budget(session, sub, plan)
    uname, children = sub.pg_username, await child_admins_of(session, sub.pg_username)
    added = await read_hand_added(session, get_pg(), sub.pg_username)
    before = total_of(sub)
    carried_gb = await _carried_after_renewal(session, sub, plan) if fresh is None else 0
    carried_gb += await prepaid_volume(session, sub)
    await _claim_renewal(session, sub)
    if plan_carries_unused(plan) and total_of(sub) != before:
        # The unused volume was worked out from a capacity that has changed since.
        raise ValueError(CAPACITY_CHANGED)
    if not is_current_capacity_plan(plan):
        # Checked before the charge; the parent stays locked until this renewal commits.
        await assert_child_growth_fits(
            session, pg_username=sub.pg_username,
            add_gb=max(0, int(getattr(plan, "included_gb", 0) or 0)) + carried_gb
            - int(sub.base_gb or 0) - int(sub.carried_gb or 0),
        )
    total = with_added(_total_after_renewal(sub, plan, moving=moving, carried_gb=carried_gb), added)
    await assert_total_covers_shares(session, sub.pg_username, total)
    invoice = compute_renew_invoice(plan, sub, moving=moving)
    price = fresh.amount if fresh is not None else int(invoice["total"])
    if scheduled is not None and price > scheduled.at_most:
        raise ValueError(PRICE_ABOVE_AGREED)
    amount = price if charge_wallet else 0
    if amount > 0:
        await debit_wallet(
            session, payer, amount, reason=f"reseller_renew:{sub.pg_username}:g{sub.renew_generation}", commit=False,
        )
    await mark_order_applied(session, order_id)
    snapshot = _RenewSnapshot.of(sub)
    _extend_period(
        sub, plan, _utcnow(), moving=moving, carried_gb=carried_gb, starts_now=fresh is not None,
        paid=fresh.worth if fresh is not None else amount or collected,
    )
    sub.prepaid_gb = 0
    refilled = await queue_refill(session, [uname, *children]) if timed else []
    before_move = await _move_profile_to_plan(session, sub.pg_username, int(plan.id)) if moving else None
    change = await record_change(
        session, sub, from_plan_id=(before_move.plan_id if before_move else snapshot.plan_id) if moving else int(plan.id), target=plan,
        way=WAY_RENEWAL if fresh is None else WAY_FRESH, amount=amount or collected, scheduled=scheduled,
    )
    await session.commit()

    warnings: list[str] = []
    try:
        lifted = frozenset(kind for kind in EXTRA_KINDS if moving and lifts_limit(plan, kind))
        outcome = await _apply_renewal_on_panel(session, sub, warnings, refills_volume=timed, lifted=lifted, added=added)
    except _RenewRefused:
        await put_profile_back(session, sub.pg_username, before_move)
        await undo_change(session, change)
        await unmark_order_applied(session, order_id)
        await forget_refill(session, refilled)
        await _undo_refused_renewal(session, sub, snapshot, payer=payer, amount=amount)
        raise ValueError(RENEW_REFUSED) from None
    if timed:
        await forget_recent_count(session, [uname, *children])
    await session.commit()
    if snapshot.access_status == STATUS_EXPIRED:
        await _sync_shop_bot(session, sub.pg_username)
    return {
        "amount": amount, "invoice": invoice, "expires_at": sub.expires_at, "restore": outcome.restored,
        "timed": timed, "usage_reset": outcome.usage_reset, "warnings": warnings,
    }


async def record_unit_extra(
    session: AsyncSession,
    *,
    pg_username: str,
    gb: int = 0,
    users: int = 0,
) -> PgAdminSubscription | None:
    """Track quick-buy extras (1/5/10…) on the shared subscription SoT."""
    uname = normalize_pg_username(pg_username)
    if not uname:
        return None
    sub = await get_or_create_subscription(session, uname)
    previous_gb = _total_gb(sub)
    previous_users = _total_users(sub)
    if gb:
        sub.extra_gb_purchased = int(sub.extra_gb_purchased or 0) + max(0, int(gb))
    if users:
        sub.extra_users_purchased = int(sub.extra_users_purchased or 0) + max(0, int(users))
    await session.flush()
    await assert_parent_has_room(session, pg_username=sub.pg_username, previous_total_gb=previous_gb)
    await _assert_owner_capacity_budget(
        session,
        target_pg_username=sub.pg_username,
        next_total_gb=_total_gb(sub),
        next_total_users=int(sub.base_users or 0) + int(sub.extra_users_purchased or 0),
        previous_total_gb=previous_gb,
        previous_total_users=previous_users,
    )
    return sub


EXPIRY_TICK_LIMIT = 100


async def _claim_expiry_warning(session: AsyncSession, sub_id: int, now: datetime) -> bool:
    """Mark one warning as sent and commit, so a repeated or parallel tick sends it once."""
    claimed = await session.execute(
        update(PgAdminSubscription)
        .where(PgAdminSubscription.id == int(sub_id), PgAdminSubscription.warn_sent_at.is_(None))
        .values(warn_sent_at=now)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return claimed.rowcount == 1


async def _send_expiry_warnings(session: AsyncSession, now: datetime) -> int:
    """Warn the active subscriptions that end within the days the owner chose; returns how many."""
    from app.services.representative_plan_settings import end_warning_days  # it prices a plan with this module
    from app.services.subscription_notices import notify_subscription_ending  # aiogram stack, only when due

    days = await end_warning_days(session)
    if days <= 0:
        return 0

    payg_shop = (
        select(ResellerProfile.id)
        .where(
            ResellerProfile.pg_admin_username == PgAdminSubscription.pg_username,
            func.lower(ResellerProfile.billing_mode) == BILLING_MODE_PAYG,
        )
        .exists()
    )
    due = (
        await session.scalars(
            select(PgAdminSubscription)
            .where(
                PgAdminSubscription.access_status == STATUS_ACTIVE,
                PgAdminSubscription.expires_at > now,
                PgAdminSubscription.expires_at <= now + timedelta(days=days),
                PgAdminSubscription.warn_sent_at.is_(None),
                ~payg_shop,
            )
            .order_by(PgAdminSubscription.id)
            .limit(EXPIRY_TICK_LIMIT)
        )
    ).all()
    warned = 0
    for sub_id in [int(sub.id) for sub in due]:
        if not await _claim_expiry_warning(session, sub_id, now):
            continue
        warned += 1
        try:
            await notify_subscription_ending(session, await session.get(PgAdminSubscription, sub_id))
        except Exception:
            logger.warning("expiry warning failed subscription=%s", sub_id, exc_info=True)
            await rollback_quiet(session)
    return warned


async def run_subscription_expiry_tick(session: AsyncSession) -> dict[str, int]:
    """Scheduler: expire due subscriptions; skip PAYG-linked plans.

    Processes at most ``EXPIRY_TICK_LIMIT`` due rows per tick. Each expiry claims and
    commits on its own so a renew cannot be overwritten by a stale in-memory row.
    """
    from app.services.subscription_notices import notify_subscription_ended  # aiogram stack, only when due

    await finish_pending_access(session)
    now = _utcnow()
    result = await session.execute(
        select(PgAdminSubscription.id)
        .where(
            PgAdminSubscription.access_status == STATUS_ACTIVE,
            PgAdminSubscription.expires_at.is_not(None),
            PgAdminSubscription.expires_at <= now,
            # The end of a sub-representative is acted on by its derived state (``representative_child_period``).
            PgAdminSubscription.pg_username.not_in(family_admins()),
        )
        .order_by(PgAdminSubscription.id)
        .limit(EXPIRY_TICK_LIMIT)
    )
    due_ids = [int(sub_id) for sub_id in result.scalars().all()]
    stats = {
        "expired": 0, "skipped_payg": 0, "skipped": 0, "aborted": 0, "errors": 0, "warned": 0,
    }

    stats["warned"] = await _send_expiry_warnings(session, now)

    for sub_id in due_ids:
        # Read per row: a failed notice before it may have rolled the session back.
        sub = await session.get(PgAdminSubscription, sub_id, populate_existing=True)
        if sub is None:
            continue
        plan = None
        if sub.plan_id:
            plan = await session.get(ResellerPlan, int(sub.plan_id))
        if plan is not None and str(getattr(plan, "billing_mode", "") or "").lower() == "payg":
            stats["skipped_payg"] += 1
            continue
        rp = (
            await session.execute(
                select(ResellerProfile).where(
                    ResellerProfile.pg_admin_username == sub.pg_username
                )
            )
        ).scalar_one_or_none()
        if rp is not None and is_payg(rp):
            stats["skipped_payg"] += 1
            continue
        try:
            # Expire commits its own claim; never batch-commit over a renewed row.
            outcome = await expire_subscription(session, sub, commit=True)
            if outcome.get("skipped"):
                stats["skipped"] += 1
            elif outcome.get("aborted"):
                stats["aborted"] += 1
            elif outcome.get("already"):
                stats["expired"] += 1
            else:
                stats["expired"] += 1
                try:
                    await notify_subscription_ended(session, sub)
                except Exception:
                    logger.warning("expired notify failed %s", sub.pg_username, exc_info=True)
                    await rollback_quiet(session)
        except Exception:
            stats["errors"] += 1
            logger.exception("expire tick failed admin=%s", sub.pg_username)

    return stats


ADDON_LIST_LIMIT = 60


def _prefer_category_addons(packs: list[ResellerPlan]) -> list[ResellerPlan]:
    """Drop a general pack when a categorised pack offers the same kind and amount; keep the order."""

    def bundle(pack: ResellerPlan) -> tuple[str, int]:
        kind = plan_kind_of(pack)
        return kind, int(pack.addon_gb or 0) if kind == PLAN_KIND_ADDON_VOLUME else int(pack.addon_users or 0)

    specific = {bundle(pack) for pack in packs if pack.category_id is not None}
    return [pack for pack in packs if pack.category_id is not None or bundle(pack) not in specific]


async def list_addon_plans(
    session: AsyncSession,
    *,
    kind: str | None = None,
    category_id: int | None | object = ...,
) -> list[ResellerPlan]:
    """Active reseller capacity packs.

    Omit ``category_id`` for the full catalog (admin lists). Pass the subscription-plan category
    to get what a plan of that category may buy: its own packs plus the packs without a category,
    which fit every category (``None`` means a plan without a category: general packs only). A
    general pack is hidden when a pack of the category sells the same bundle.
    """
    kinds = [kind] if kind in {PLAN_KIND_ADDON_VOLUME, PLAN_KIND_ADDON_USERS} else [
        PLAN_KIND_ADDON_VOLUME, PLAN_KIND_ADDON_USERS,
    ]
    q = select(ResellerPlan).where(ResellerPlan.is_active.is_(True), ResellerPlan.plan_kind.in_(kinds))
    if category_id is not ...:
        fits = ResellerPlan.category_id.is_(None)
        if category_id is not None:
            fits = or_(fits, ResellerPlan.category_id == int(category_id))
        q = q.where(fits)
    q = q.order_by(ResellerPlan.sort_order, ResellerPlan.id).limit(ADDON_LIST_LIMIT)
    packs = list((await session.execute(q)).scalars().all())
    return _prefer_category_addons(packs) if category_id is not ... else packs


# Same caps as user-service extend (admin free adjust).
MAX_ADJUST_DAYS = 3650
MAX_ADJUST_GB = 10_000
VOLUME_IS_UNLIMITED = "حجم این نماینده نامحدود است و کم یا زیاد نمی‌شود؛ برای محدود کردن، پلن او را عوض کنید"
ADJUST_REFUSED = "پاسارگارد تغییر حجم را نپذیرفت؛ چیزی تغییر نکرد"
ADJUST_UNKNOWN = "پاسخ پاسارگارد برای تغییر حجم نرسید؛ قبل از تکرار، حجم فعلی نماینده را در پاسارگارد ببینید"
VOLUME_WOULD_BE_ZERO = "با این کاهش حجم نماینده صفر می‌شود و صفر یعنی نامحدود؛ مقدار کمتری وارد کنید"


async def _adjusted(session: AsyncSession, sub: PgAdminSubscription) -> dict[str, Any]:
    """The subscription as it is now; ``total_gb`` includes what was added on the panel by hand."""
    from app.services.pasarguard import get_pg

    total = total_of(sub)
    try:
        total = with_added(total, await read_hand_added(session, get_pg(), sub.pg_username))
    except PgCapacityUnreadable:
        logger.info("the total of %s is shown as recorded: the panel did not answer", sub.pg_username)
    return {
        "expires_at": sub.expires_at,
        "base_gb": int(sub.base_gb or 0),
        "extra_gb": int(sub.extra_gb_purchased or 0),
        "total_gb": total.gb,
        "pg_username": sub.pg_username,
    }


def _change_volume(sub: PgAdminSubscription, gb: int) -> None:
    """Add to the bought extras; a reduction takes carried volume, then extras, then the package's own volume."""
    extra = max(0, int(sub.extra_gb_purchased or 0))
    if gb > 0:
        sub.extra_gb_purchased = extra + gb
        return
    carried = max(0, int(sub.carried_gb or 0))
    if carried:
        sub.carried_gb = max(0, carried + gb)
    from_sold = max(0, -gb - carried)
    from_extra = min(extra, from_sold)
    sub.extra_gb_purchased = extra - from_extra
    sub.base_gb = max(0, int(sub.base_gb or 0) - (from_sold - from_extra))


def _change_days(sub: PgAdminSubscription, days: int) -> bool:
    """Move the end date; True when an ended subscription has time again and must be reopened."""
    now, current = _utcnow(), _as_aware(sub.expires_at)
    if current is None and days < 0:
        raise ValueError("اشتراک بدون انقضا است — کاهش روز ممکن نیست")
    sub.expires_at = (current or now) + timedelta(days=days)
    if days > 0:
        sub.warn_sent_at = None
    if sub.expires_at <= now:
        return False
    if sub.access_status != STATUS_EXPIRED:
        sub.expired_at = None
        return False
    # As in a renewal: active first, and the scheduler repeats what the panel does not confirm.
    sub.access_status, sub.expired_at, sub.access_pending = STATUS_ACTIVE, None, True
    return True


async def _adjust_share(session: AsyncSession, sub: PgAdminSubscription, gb: int, parent: str) -> None:
    """Change a sub-representative's share; it comes out of the parent's package, or goes back to it."""
    from app.services.pasarguard import get_pg

    previous_gb = _total_gb(sub)
    if previous_gb <= 0:
        raise ValueError(VOLUME_IS_UNLIMITED)
    if previous_gb + gb <= 0:
        raise ValueError(VOLUME_WOULD_BE_ZERO)
    pg = get_pg()
    added = {name: await read_hand_added(session, pg, name) for name in (parent, sub.pg_username)}
    _change_volume(sub, gb)
    await session.flush()
    await assert_parent_has_room(session, pg_username=sub.pg_username, previous_total_gb=previous_gb)
    # Both limits are flagged: the parent's is lowered before this one is raised.
    await session.commit()
    await push_family_limits(session, parent, pg, added=added)
    await session.refresh(sub)


async def _live_volume(session: AsyncSession, sub: PgAdminSubscription) -> tuple[int, HandAdded]:
    """The admin's own volume limit in bytes, and what of it was added by hand; a lost limit counts as recorded."""
    from app.services.pasarguard import get_pg

    if await limits_are_pending(session, sub.pg_username):
        raise PgCapacityUnreadable(LIMITS_NOT_CONFIRMED)
    live = await read_live_limits(get_pg(), sub.pg_username)
    if live.volume_bytes > 0:
        return live.volume_bytes, await hand_added_in(session, sub.pg_username, live)
    recorded = limits_with(total_of(sub), await shares_passed_on(session, sub.pg_username), NONE_ADDED)
    if recorded.volume_bytes <= 0:
        raise ValueError(VOLUME_IS_UNLIMITED)
    return recorded.volume_bytes, NONE_ADDED


async def _record_adjustment(
    session: AsyncSession, sub: PgAdminSubscription, gb: int, *, added: HandAdded
) -> None:
    """Keep the record in step: a gift is not a sale, and a reduction takes gifts before what was sold."""
    previous_gb = _total_gb(sub)
    if gb < 0 and previous_gb > 0:
        from_sold = -(-max(0, -gb * int(GB) - added.volume_bytes) // int(GB))
        _change_volume(sub, -from_sold)
    elif gb > 0 and await parent_shop_of(session, sub.pg_username) is not None:
        # One from before shares existed: its recorded volume is what its parent answers for.
        _change_volume(sub, gb)
    await session.flush()
    await assert_parent_has_room(session, pg_username=sub.pg_username, previous_total_gb=previous_gb)


async def _adjust_own_volume(session: AsyncSession, sub: PgAdminSubscription, gb: int) -> None:
    """Change the admin's live limit by ``gb``. More volume is the owner's gift: kept, and never priced."""
    from app.services.pasarguard import get_pg

    if int(sub.base_gb or 0) <= 0:
        sub.base_gb = (await included_by_plan(session, sub)).gb
    live, added = await _live_volume(session, sub)
    target = live + gb * int(GB)
    passed_on = await shares_passed_on(session, sub.pg_username)
    await assert_total_covers_shares(
        session, sub.pg_username, Share(gb=max(KEPT_BY_PARENT, passed_on.gb + target // int(GB)))
    )
    if target < int(GB):
        raise ValueError(VOLUME_WOULD_BE_ZERO)
    await _record_adjustment(session, sub, gb, added=added)
    users = _total_users(sub)
    await _assert_owner_capacity_budget(
        session, target_pg_username=sub.pg_username, next_total_gb=passed_on.gb + -(-target // int(GB)),
        next_total_users=users, previous_total_gb=passed_on.gb + -(-live // int(GB)), previous_total_users=users,
    )
    try:
        await get_pg().modify_admin(sub.pg_username, {"data_limit": target})
    except Exception as exc:
        logger.exception("admin adjust: writing the limit failed admin=%s", sub.pg_username)
        raise ValueError(ADJUST_REFUSED if is_hard_panel_rejection(exc) else ADJUST_UNKNOWN) from None
    await session.commit()


async def admin_adjust_reseller_subscription(
    session: AsyncSession,
    profile: ResellerProfile,
    *,
    extra_days: int = 0,
    extra_gb: int = 0,
) -> dict[str, Any]:
    """Owner-admin free adjust of reseller PG subscription days/GB (signed deltas).

    Not the paid buy_extra path: added volume is a gift that renewals keep and never price.
    Fail-closed without pg username / subscription row. A change of days alone writes no limit.
    """
    days_n = int(extra_days or 0)
    gb_n = int(extra_gb or 0)
    if days_n == 0 and gb_n == 0:
        raise ValueError("حداقل یک مقدار غیرصفر وارد کنید")
    if abs(days_n) > MAX_ADJUST_DAYS:
        raise ValueError("تعداد روز نامعتبر است")
    if abs(gb_n) > MAX_ADJUST_GB:
        raise ValueError("حجم نامعتبر است")

    uname = (getattr(profile, "pg_admin_username", None) or "").strip()
    if not uname:
        raise ValueError("ادمین پاسارگارد برای این نماینده تنظیم نشده است")

    sub = await get_subscription(session, uname)
    if sub is None:
        raise ValueError("اشتراک پاسارگارد برای این نماینده یافت نشد")

    reopens = _change_days(sub, days_n) if days_n != 0 else False
    if gb_n != 0:
        parent = await parent_admin_of(session, uname)
        if parent is not None:
            await _adjust_share(session, sub, gb_n, parent)
        else:
            await _adjust_own_volume(session, sub, gb_n)
    else:
        await session.commit()
    if reopens:
        await restore_subscription_access(session, sub, commit=True)
        await _sync_shop_bot(session, sub.pg_username)
    return await _adjusted(session, sub)
