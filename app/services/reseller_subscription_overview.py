"""What a shop owner sees of their own reseller subscription: capacity, time, wallet and buyable packs.

One read model for the Mini App «اشتراک نمایندگی» screen. It reads local rows plus, best effort,
the panel admin's live usage; a panel that does not answer leaves the usage out instead of failing
the screen. The ``generation`` it returns must come back with the next purchase or renewal.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, PgAdminSubscription, ResellerPlan, ResellerProfile
from app.py_compat import TIMEOUT_ERRORS
from app.services.billing import GB, is_payg
from app.services.hand_added import shown_total
from app.services.package_changes import WAY_NEXT_PERIOD, WAY_RENEW
from app.services.package_relations import RELATION_CURRENT
from app.services.package_schedule import NEXT_EXPLAIN
from app.services.pg_admin_subscription import (
    NO_TIME_RENEWAL,
    PLAN_KIND_ADDON_VOLUME,
    STATUS_ACTIVE,
    compute_renew_invoice,
    get_subscription,
    is_subscription_plan,
    list_addon_plans,
    plan_has_time,
    plan_kind_of,
)
from app.services.representative_shares import total_of
from app.services.reseller_capacity import (
    plan_allows_buy_extra,
    plan_extra_gb_price,
    plan_extra_user_price,
)
from app.services.reseller_plan_extra_packs import (
    KIND_GB,
    KIND_USERS,
    active_amounts_for_plan,
)
from app.services.reseller_package import (
    MOVE_UNTIMED_EXPLAIN,
    RENEW_EXPLAIN,
    AdminUsage,
    PackageChoice,
    PackageOverview,
    package_overview,
    read_admin_usage,
    renew_confirm_warnings_from_invoice,
    renewal_volume_note,
)
from app.services.wallet import get_wallet_balance

logger = logging.getLogger(__name__)

USAGE_READ_TIMEOUT_SEC = 6.0
SECONDS_PER_DAY = 86400
NOT_AVAILABLE_PAYG = "پلن مصرفی تمدید زمانی ندارد؛ از شارژ کیف پول استفاده کنید"
NOT_AVAILABLE_EXPIRED = "اشتراک منقضی شده است؛ اول تمدید کنید"
START_NOW = "از همین حالا با دورهٔ تازه"
APPLY_NOW = "همین حالا"
FROM_NEXT = "از دورهٔ بعد"
NOT_AVAILABLE_NO_PLAN = "هنوز پلن نمایندگی (اشتراک) ندارید"


@dataclass(slots=True)
class PackRow:
    id: int
    name: str
    description: str
    gb: int
    users: int
    price: int


@dataclass(slots=True)
class UnitOffer:
    unit_price: int
    options: list[int]


@dataclass(slots=True)
class PlanWay:
    """One way to have another plan: now (``renew`` or an upgrade way), or from the next period."""

    way: str
    title: str
    text: str
    amount: int
    warnings: list[str]


@dataclass(slots=True)
class PlanOption:
    """Another plan with every way open to it; the owner picks the plan first."""

    id: int
    name: str
    description: str
    gb: int
    users: int
    days: int
    label: str
    from_amount: int
    ways: list[PlanWay]


@dataclass(slots=True)
class WaitingPackage:
    """The package already chosen for the next period."""

    id: int
    name: str
    amount: int
    error: str


@dataclass(slots=True)
class SubscriptionOverview:
    wallet: int
    plan_name: str
    is_payg: bool
    status: str
    expires_at: str | None
    days_left: int | None
    # The whole capacity without the sold extras: the package, and what was added by hand.
    base_gb: int
    extra_gb: int
    base_users: int
    extra_users: int
    generation: int
    usage: dict[str, int] | None
    renew_total: int | None
    renew_days: int
    renew_note: str | None
    unavailable: str | None
    packs: list[PackRow] = field(default_factory=list)
    unit_gb: UnitOffer | None = None
    unit_users: UnitOffer | None = None
    plans: list[PlanOption] = field(default_factory=list)
    waiting: WaitingPackage | None = None

    def payload(self) -> dict:
        return asdict(self)


def _aware(value: datetime | None) -> datetime | None:
    # Stored timestamps are UTC; a naive value (from Python code or a test) is read as UTC.
    return value if value is None or value.tzinfo else value.replace(tzinfo=timezone.utc)


def _days_left(expires: datetime | None, now: datetime) -> int | None:
    if expires is None:
        return None
    seconds = (expires - now).total_seconds()
    return max(0, -(-int(seconds) // SECONDS_PER_DAY))


def _pack_row(pack: ResellerPlan) -> PackRow:
    volume = plan_kind_of(pack) == PLAN_KIND_ADDON_VOLUME
    return PackRow(
        id=int(pack.id), name=str(pack.name or ""), description=str(pack.description or ""),
        gb=int(pack.addon_gb or 0) if volume else 0, users=0 if volume else int(pack.addon_users or 0),
        price=int(pack.price or 0),
    )


async def _live_usage(uname: str) -> AdminUsage | None:
    if not uname:
        return None
    try:
        return await asyncio.wait_for(read_admin_usage(uname), USAGE_READ_TIMEOUT_SEC)
    except TIMEOUT_ERRORS:
        logger.warning("reseller usage read timed out admin=%s", uname)
        return None


def _unavailable(plan: ResellerPlan | None, profile: ResellerProfile, status: str, expired: bool) -> str | None:
    if is_payg(profile):
        return NOT_AVAILABLE_PAYG
    if plan is None or not is_subscription_plan(plan):
        return NOT_AVAILABLE_NO_PLAN
    if status != STATUS_ACTIVE or expired:
        return NOT_AVAILABLE_EXPIRED
    return None


async def _renew_note(
    session: AsyncSession, sub: PgAdminSubscription | None, plan: ResellerPlan, usage: AdminUsage | None
) -> str | None:
    return await renewal_volume_note(session, sub, plan, usage) if plan_has_time(plan) else NO_TIME_RENEWAL


async def _packages(session: AsyncSession, profile: ResellerProfile, usage: AdminUsage | None) -> PackageOverview | None:
    """The other packages; None while the panel does not answer or when this shop buys no package itself."""
    if usage is None:
        return None
    try:
        return await package_overview(session, profile, usage=usage)
    except ValueError:
        return None


def _waiting(overview: PackageOverview) -> WaitingPackage | None:
    row = overview.waiting
    return None if row is None else WaitingPackage(int(row.id), row.to_name, overview.waiting_amount, row.error or "")


def _ways(choice: PackageChoice, *, is_waiting: bool) -> list[PlanWay]:
    ways: list[PlanWay] = []
    if choice.offers and not choice.blocked:
        ways += [PlanWay(one.way, one.title, one.explanation, one.amount, []) for one in choice.offers]
    elif not choice.blocked:
        timed = plan_has_time(choice.plan)
        ways.append(PlanWay(
            WAY_RENEW, START_NOW if timed else APPLY_NOW, RENEW_EXPLAIN if timed else MOVE_UNTIMED_EXPLAIN,
            int(choice.invoice["total"]), renew_confirm_warnings_from_invoice(choice.plan, choice.invoice),
        ))
    if choice.may_wait and not is_waiting:
        ways.append(PlanWay(WAY_NEXT_PERIOD, FROM_NEXT, NEXT_EXPLAIN, int(choice.invoice["total"]), []))
    return ways


def _plans(overview: PackageOverview) -> list[PlanOption]:
    """The other plans with their ways; one that cannot be had in any way is left out."""
    waiting_id = overview.waiting.to_plan_id if overview.waiting is not None else None
    options: list[PlanOption] = []
    for choice in overview.choices:
        plan = choice.plan
        ways = [] if choice.relation == RELATION_CURRENT else _ways(choice, is_waiting=waiting_id == int(plan.id))
        if ways:
            options.append(PlanOption(
                int(plan.id), str(plan.name or ""), str(plan.description or ""), int(plan.included_gb or 0),
                int(plan.included_users or 0), int(plan.duration_days or 0), choice.label,
                min(way.amount for way in ways), ways,
            ))
    return options


async def build_overview(session: AsyncSession, *, user: BotUser, profile: ResellerProfile) -> SubscriptionOverview:
    """The owner's subscription screen. ``profile`` must already be checked to belong to ``user``."""
    uname = (profile.pg_admin_username or "").strip()
    plan = await session.get(ResellerPlan, int(profile.plan_id)) if profile.plan_id else None
    sub = await get_subscription(session, uname)
    now = datetime.now(timezone.utc)
    expires = _aware(sub.expires_at) if sub is not None else None
    status = str(sub.access_status) if sub is not None else STATUS_ACTIVE
    unavailable = _unavailable(plan, profile, status, expires is not None and expires <= now)
    invoice = compute_renew_invoice(plan, sub) if plan is not None and unavailable != NOT_AVAILABLE_PAYG else None
    usage = await _live_usage(uname)
    total = shown_total(total_of(sub), usage.limits if usage is not None else None)
    extra_gb = int(sub.extra_gb_purchased or 0) if sub else 0
    extra_users = int(sub.extra_users_purchased or 0) if sub else 0
    overview = SubscriptionOverview(
        wallet=await get_wallet_balance(session, user, shop_id=None),
        plan_name=str(plan.name or "") if plan is not None else "",
        is_payg=is_payg(profile),
        status=status,
        expires_at=expires.isoformat() if expires is not None else None,
        days_left=_days_left(expires, now),
        base_gb=max(0, total.gb - extra_gb),
        extra_gb=extra_gb,
        base_users=max(0, total.users - extra_users),
        extra_users=extra_users,
        generation=int(sub.renew_generation or 0) if sub else 0,
        usage={"users": usage.users, "used_gb": usage.used_bytes // GB} if usage is not None else None,
        renew_total=int(invoice["total"]) if invoice and plan_has_time(plan) else None,
        renew_days=int(invoice["duration_days"]) if invoice else 0,
        renew_note=await _renew_note(session, sub, plan, usage) if invoice else None,
        unavailable=unavailable,
    )
    if (packages := await _packages(session, profile, usage)) is not None:
        overview.plans, overview.waiting = _plans(packages), _waiting(packages)
    if unavailable is None and plan is not None:
        overview.packs = [_pack_row(p) for p in await list_addon_plans(session, category_id=plan.category_id)]
        if plan_allows_buy_extra(plan):
            gb_amounts = sorted(await active_amounts_for_plan(session, int(plan.id), KIND_GB))
            user_amounts = sorted(await active_amounts_for_plan(session, int(plan.id), KIND_USERS))
            if plan_extra_gb_price(plan) > 0 and gb_amounts:
                overview.unit_gb = UnitOffer(plan_extra_gb_price(plan), gb_amounts)
            if plan_extra_user_price(plan) > 0 and user_amounts:
                overview.unit_users = UnitOffer(plan_extra_user_price(plan), user_amounts)
    return overview
