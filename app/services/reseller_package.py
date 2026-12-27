"""A shop owner renewing their own reseller package, optionally moving to another package.

Moving happens at renewal: the owner pays the target package's renewal invoice, the period
extends from the current expiry and the target's capacity applies at once. Self-service is
limited to packages that differ only in capacity, duration and price (same permissions, panel
role, groups and fixed billing), so a package change can never widen or narrow what the shop
may do. The one exception is a package that lets its representatives create sub-representatives:
moving to it turns that on, and no move turns it off. A smaller package is offered only when the shop's live usage fits it.

Every renewal carries the subscription's ``renew_generation`` read when the page was shown,
so a repeated tap or form submission renews once.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, PackageChange, PgAdminSubscription, ResellerPlan, ResellerProfile
from app.services.billing import BILLING_MODE_FIXED, GB, is_payg
from app.services.db_safe import rollback_quiet
from app.services.hand_added import NONE_ADDED, HandAdded, LiveLimits, hand_added_in, live_limits_of, with_added
from app.services.new_shop_children import package_lets_children
from app.services.package_changes import ScheduledTerms, open_change
from app.services.package_fit import FamilyNeed, family_blocker, read_family_need
from app.services.package_offers import (
    WAY_DIFFERENCE,
    UpgradeOffer,
    may_start_fresh,
    unused_percent,
    upgrade_offers,
)
from app.services.package_relations import (
    RELATION_CURRENT,
    RELATION_DOWNGRADE,
    RELATION_LABELS,
    RELATION_OTHER,
    RELATION_UPGRADE,
    package_relation,
)
from app.services.pg_admin_subscription import (
    NO_TIME_RENEWAL,
    PLAN_KIND_SUBSCRIPTION,
    STATUS_ACTIVE,
    assert_move_fits_owner_budget,
    compute_renew_invoice,
    get_or_create_subscription,
    get_subscription,
    is_subscription_plan,
    plan_has_time,
    EXTRA_GB,
    EXTRA_USERS,
    plan_keeps_extra,
    plan_kind_of,
    renew_subscription,
)
from app.services.pg_quota import _as_int
from app.services.representative_rights import grant_with_package
from app.services.representative_shares import Share
from app.services.representative_plan_settings import (
    CHANGE_OFF,
    PlanRules,
    assert_may_change_plan,
    in_running_period,
    plan_rules,
)
from app.services.reseller_shop_gates import assert_buys_from_the_platform, assert_shop_allows_renew
from app.services.resellers import normalize_feature_perms, parse_perms
from app.services.switched_off import ADMIN_OFF, is_switched_off
from app.services.unused_volume import renewal_note, unused_gb

logger = logging.getLogger(__name__)

PRICE_CHANGED = "مبلغ این پلن تغییر کرده است؛ صفحه را دوباره باز کنید"
NEEDS_SUPPORT = "تغییر به این پلن با هماهنگی پشتیبانی انجام می‌شود"
STALE_PAGE = "این صفحه قدیمی است یا تمدید دیگری همین حالا انجام شد؛ صفحه را دوباره باز کنید"
USAGE_UNREADABLE = "مصرف فعلی از پنل خوانده نشد؛ کمی بعد دوباره تلاش کنید"
PACKAGE_LIST_LIMIT = 30
RENEW_EXPLAIN = (
    "با تمدید، دسترسی باز می‌شود و مصرف خود ادمین (حجم پلن) صفر می‌شود. "
    "مصرف مشتریان شما دست‌نخورده می‌ماند. انتقال زمان و حجم مانده و حفظ ظرفیت اضافه را تنظیمات پلن مشخص می‌کند."
)
MOVE_UNTIMED_EXPLAIN = (
    "ظرفیت پلن جدید همین حالا اعمال می‌شود. این پلن زمان ندارد، پس زمان و مصرف تغییری نمی‌کند."
)
WALLET_PAY_HINT = "با پرداخت از کیف پول، مبلغ همین حالا کسر و تمدید اعمال می‌شود."
EXTRAS_CLEARED_WARN = (
    "توجه: حجم/کاربر اضافهٔ خریداری‌شده با این تمدید پاک می‌شود و در مبلغ تمدید حساب نمی‌شود."
)
EXTRA_GB_CLEARED_WARN = (
    "توجه: حجم اضافهٔ خریداری‌شده با این تمدید پاک می‌شود و در مبلغ تمدید حساب نمی‌شود؛ کاربر اضافه می‌ماند."
)
EXTRA_USERS_CLEARED_WARN = (
    "توجه: کاربر اضافهٔ خریداری‌شده با این تمدید پاک می‌شود و در مبلغ تمدید حساب نمی‌شود؛ حجم اضافه می‌ماند."
)


def _extras_cleared_warning(invoice: dict) -> str | None:
    gb, users = int(invoice.get("cleared_extra_gb") or 0), int(invoice.get("cleared_extra_users") or 0)
    if gb and users:
        return EXTRAS_CLEARED_WARN
    if gb:
        return EXTRA_GB_CLEARED_WARN
    return EXTRA_USERS_CLEARED_WARN if users else None


@dataclass(slots=True)
class AdminUsage:
    users: int
    used_bytes: int
    is_off: bool = False
    # The admin's own limits; None when the caller did not read them.
    limits: LiveLimits | None = None


@dataclass(slots=True)
class PackageChoice:
    plan: ResellerPlan
    relation: str
    invoice: dict
    blocked: str | None
    # Ways to move up now without paying the whole renewal; empty means the move is a renewal.
    offers: tuple[UpgradeOffer, ...] = ()
    # May be chosen now to start, and be paid, when the current period ends.
    may_wait: bool = False

    @property
    def label(self) -> str:
        return RELATION_LABELS[self.relation]

    @property
    def lets_children(self) -> bool:
        return package_lets_children(self.plan)


@dataclass(slots=True)
class PackageOverview:
    sub: PgAdminSubscription | None
    current: ResellerPlan | None
    generation: int
    choices: list[PackageChoice]
    usage: AdminUsage | None
    # The package already chosen for the next period.
    waiting: PackageChange | None = None

    @property
    def waiting_amount(self) -> int:
        """What the chosen package costs with the extras bought until now."""
        if self.waiting is None:
            return 0
        plan_id = self.waiting.to_plan_id
        priced = next((one.invoice["total"] for one in self.choices if int(one.plan.id) == plan_id), None)
        return int(self.waiting.amount if priced is None else priced)

    @property
    def expires_at_iso(self) -> str | None:
        expires = self.sub.expires_at if self.sub is not None else None
        if expires is None:
            return None
        # Stored timestamps are UTC; a naive value (from Python code or a test) is read as UTC.
        return (expires if expires.tzinfo else expires.replace(tzinfo=timezone.utc)).isoformat()


def _limits(plan: ResellerPlan, sub: PgAdminSubscription | None, added: HandAdded) -> tuple[int, int]:
    """(users, gb) after renewing onto ``plan``; 0 = unlimited.

    Bought extras count only when the target plan keeps that kind on renew. What was added by hand stays.
    """
    users = max(0, int(plan.included_users or 0))
    gb = max(0, int(plan.included_gb or 0))
    if sub is not None and users and plan_keeps_extra(plan, EXTRA_USERS):
        users += int(sub.extra_users_purchased or 0)
    if sub is not None and gb and plan_keeps_extra(plan, EXTRA_GB):
        gb += int(sub.extra_gb_purchased or 0)
    if sub is not None and gb:
        # Used on top of the package in this period; the renewal empties the counter it is compared with.
        gb += int(sub.carried_gb or 0)
    whole = with_added(Share(gb=gb, users=users), added)
    return whole.users, whole.gb


def renew_confirm_warnings_from_invoice(plan: ResellerPlan, invoice: dict) -> list[str]:
    """Warnings shown before the owner pays, from a server-side renew invoice."""
    warnings: list[str] = []
    cleared = _extras_cleared_warning(invoice)
    if cleared:
        warnings.append(cleared)
    if plan_has_time(plan) and not bool(invoice.get("carry_remaining_period", True)):
        warnings.append("زمان باقی‌مانده منتقل نمی‌شود؛ دوره از همین الان شروع می‌شود.")
    if invoice.get("volume_note"):
        warnings.append(str(invoice["volume_note"]))
    return warnings


def _is_other_package(current: ResellerPlan | None, target: ResellerPlan) -> bool:
    return current is None or int(target.id) != int(current.id)


def _group_set(plan: ResellerPlan) -> frozenset[str]:
    return frozenset(p.strip() for p in str(plan.pg_group_ids or "").split(",") if p.strip())


def _limits_groups(plan: ResellerPlan) -> bool:
    return getattr(plan, "limit_to_groups", False) is True


def plan_permissions(plan: ResellerPlan) -> frozenset[str]:
    return frozenset(parse_perms(normalize_feature_perms(plan.web_permissions or plan.bot_permissions)))


def _is_fixed_subscription(plan: ResellerPlan) -> bool:
    billing = str(plan.billing_mode or "fixed").strip().lower()
    return plan_kind_of(plan) == PLAN_KIND_SUBSCRIPTION and billing == "fixed"


def switch_blocker(current: ResellerPlan | None, target: ResellerPlan) -> str | None:
    """Why the owner may not move to ``target`` alone, or None when they may."""
    if not target.is_active or bool(target.is_system) or not _is_fixed_subscription(target):
        return "این پلن برای تمدید در دسترس نیست"
    if current is None or not _is_fixed_subscription(current):
        return NEEDS_SUPPORT
    same_rules = (
        target.pg_role_id == current.pg_role_id
        and _group_set(target) == _group_set(current)
        and _limits_groups(target) == _limits_groups(current)
        and plan_permissions(target) == plan_permissions(current)
    )
    return None if same_rules else NEEDS_SUPPORT


def owner_blocker(current: ResellerPlan | None, target: ResellerPlan) -> str | None:
    """Why even the platform owner may not move a representative to ``target``."""
    if not target.is_active or bool(target.is_system) or not _is_fixed_subscription(target):
        return "این پلن برای تمدید در دسترس نیست"
    if current is not None and str(current.billing_mode or "fixed").strip().lower() != "fixed":
        return "نمایندهٔ مصرفی از این‌جا پلن نمی‌گیرد"
    return None


def may_start_next_period(
    current: ResellerPlan | None, target: ResellerPlan, sub: PgAdminSubscription | None, now: datetime
) -> bool:
    """Whether ``target`` may be chosen now for the period after the running one; a larger one is had at once."""
    if sub is None or sub.expires_at is None or sub.access_status != STATUS_ACTIVE or not plan_has_time(target):
        return False
    ends = sub.expires_at if sub.expires_at.tzinfo else sub.expires_at.replace(tzinfo=timezone.utc)
    is_smaller = package_relation(current, target) in (RELATION_DOWNGRADE, RELATION_OTHER)
    return ends > now and is_smaller and switch_blocker(current, target) is None


def usage_blocker(
    target: ResellerPlan, sub: PgAdminSubscription | None, usage: AdminUsage, added: HandAdded = NONE_ADDED
) -> str | None:
    users, gb = _limits(target, sub, added)
    if users and usage.users > users:
        return f"الان {usage.users} کاربر دارید و این پلن {users} کاربر ظرفیت دارد"
    if gb and usage.used_bytes > gb * GB:
        used_gb = -(-usage.used_bytes // GB)
        return f"الان {used_gb} گیگ مصرف شده و این پلن {gb} گیگ حجم دارد"
    return None


async def _family_need(
    session: AsyncSession, profile: ResellerProfile, usage: AdminUsage, *, count_now: bool = False
) -> FamilyNeed:
    return await read_family_need(
        session, profile, own_users=usage.users, used_bytes=usage.used_bytes, count_now=count_now
    )


def _family_blocker(
    target: ResellerPlan, sub: PgAdminSubscription | None, usage: AdminUsage, added: HandAdded, need: FamilyNeed
) -> str | None:
    users, gb = _limits(target, sub, added)
    if not plan_has_time(target):
        # Nothing is emptied on such a move, so this period's usage still counts.
        need = replace(need, sold_bytes=need.sold_bytes + usage.used_bytes)
    return family_blocker(Share(gb=gb, users=users), need)


async def read_admin_usage(pg_username: str) -> AdminUsage | None:
    """Live users and used traffic of the shop's panel admin; None when unreadable."""
    # Deferred: the panel client pulls in the HTTP stack, not needed to list packages offline.
    from app.services.pasarguard import get_pg

    try:
        admin = await get_pg().get_admin(pg_username)
    except Exception:
        logger.warning("read admin usage failed admin=%s", pg_username, exc_info=True)
        return None
    if not isinstance(admin, dict) or not admin:
        return None
    users = _as_int(admin.get("total_users")) or _as_int(admin.get("users_count")) or 0
    used = _as_int(admin.get("used_traffic")) or _as_int(admin.get("traffic_used")) or 0
    return AdminUsage(users=max(0, users), used_bytes=max(0, used), is_off=is_switched_off(admin),
                      limits=live_limits_of(admin))


async def renewal_volume_note(
    session: AsyncSession, sub: PgAdminSubscription | None, plan: ResellerPlan, usage: AdminUsage | None
) -> str | None:
    """What renewing onto ``plan`` does with the volume this period did not use, shown before the payment."""
    left = await _left_gb(session, sub, usage)
    return renewal_note(plan, timed=plan_has_time(plan), left_gb=left)


async def _left_gb(session: AsyncSession, sub: PgAdminSubscription | None, usage: AdminUsage | None) -> int | None:
    if usage is None or usage.limits is None:
        return None
    return await unused_gb(session, sub, usage.limits, usage.used_bytes)


def _is_off_by_hand(sub: PgAdminSubscription | None, usage: AdminUsage | None) -> bool:
    """The owner turned the panel admin off: an ended or still changing subscription is the bot's own doing."""
    return bool(
        usage is not None and usage.is_off and sub is not None
        and sub.access_status == STATUS_ACTIVE and not sub.access_pending
    )


def _pg_username(profile: ResellerProfile) -> str:
    uname = (profile.pg_admin_username or "").strip()
    if not uname:
        raise ValueError("ادمین پاسارگارد برای این نماینده تنظیم نشده است")
    return uname


async def _subscription_plans(session: AsyncSession) -> list[ResellerPlan]:
    """What a representative with a period may move to; a plan paid by usage has no period to buy."""
    return list(
        await session.scalars(
            select(ResellerPlan)
            .where(
                ResellerPlan.is_active.is_(True), ResellerPlan.is_system.is_(False),
                ResellerPlan.plan_kind == PLAN_KIND_SUBSCRIPTION, ResellerPlan.billing_mode == BILLING_MODE_FIXED,
            )
            .order_by(ResellerPlan.sort_order, ResellerPlan.id)
            .limit(PACKAGE_LIST_LIMIT)
        )
    )


def _follow_rules(choice: PackageChoice, rules: PlanRules, *, running: bool) -> bool:
    """Close what the owner's switches close on ``choice``; False when nothing of it is left to show."""
    if choice.relation == RELATION_CURRENT:
        return True
    choice.may_wait = choice.may_wait and rules.may_choose_next
    if running and not rules.may_change:
        choice.blocked, choice.offers = CHANGE_OFF, ()
        return choice.may_wait
    return True


async def package_overview(
    session: AsyncSession, profile: ResellerProfile, *, usage: AdminUsage | None = None
) -> PackageOverview:
    """The current package first, then every package the owner could renew into.

    ``usage`` is the panel's answer when the caller already has it.
    """
    await assert_buys_from_the_platform(session, profile)
    if is_payg(profile):
        raise ValueError("پلن مصرفی تمدید زمانی ندارد — از شارژ کیف پول استفاده کنید")
    uname = _pg_username(profile)
    sub = await get_subscription(session, uname)
    current = await session.get(ResellerPlan, int(profile.plan_id)) if profile.plan_id else None
    usage = usage or await read_admin_usage(uname)
    added = await hand_added_in(session, uname, usage.limits) if usage is not None else NONE_ADDED
    need = await _family_need(session, profile, usage) if usage is not None else FamilyNeed()
    left_gb = await _left_gb(session, sub, usage)
    now = datetime.now(timezone.utc)
    unused = await unused_percent(session, sub, usage.used_bytes, added) if usage and may_start_fresh(current, sub, now) else None
    waiting = await open_change(session, sub)
    rules, running = await plan_rules(session), in_running_period(current, sub, now)
    choices: list[PackageChoice] = []
    plans = await _subscription_plans(session)
    if current is not None and is_subscription_plan(current) and all(int(p.id) != int(current.id) for p in plans):
        plans.insert(0, current)
    for plan in plans:
        relation = package_relation(current, plan)
        blocked = NO_TIME_RENEWAL if relation == RELATION_CURRENT and not plan_has_time(plan) else (
            None if relation == RELATION_CURRENT else switch_blocker(current, plan)
        )
        offers: tuple[UpgradeOffer, ...] = ()
        may_wait = False
        if blocked is None and relation == RELATION_UPGRADE:
            offers = upgrade_offers(current, plan, sub, now, unused_percent=unused)
        # Post-renew capacity (extras dropped when the target plan does not keep them).
        if blocked is None and usage is not None:
            blocked = ADMIN_OFF if _is_off_by_hand(sub, usage) else usage_blocker(plan, sub, usage, added)
            if blocked not in (None, ADMIN_OFF) and (in_period := [o for o in offers if o.way == WAY_DIFFERENCE]):
                # Bought extras stay until the period ends, so what does not fit a renewal fits this.
                blocked, offers = None, tuple(in_period)
            if blocked != ADMIN_OFF and relation in (RELATION_DOWNGRADE, RELATION_OTHER):
                # What this period used is no obstacle to the next one, only what the family still holds.
                unfit = _family_blocker(plan, sub, usage, added, need)
                may_wait = unfit is None and may_start_next_period(current, plan, sub, now)
                blocked = blocked or unfit
        invoice = compute_renew_invoice(plan, sub, moving=_is_other_package(current, plan))
        invoice["volume_note"] = renewal_note(plan, timed=plan_has_time(plan), left_gb=left_gb)
        choice = PackageChoice(
            plan=plan, relation=relation, invoice=invoice, blocked=blocked, offers=offers, may_wait=may_wait,
        )
        if _follow_rules(choice, rules, running=running) or (waiting is not None and waiting.to_plan_id == int(plan.id)):
            choices.append(choice)
    choices.sort(key=lambda c: (c.relation != RELATION_CURRENT, c.blocked is not None))
    return PackageOverview(
        sub=sub, current=current, generation=int(sub.renew_generation or 0) if sub else 0, choices=choices,
        usage=usage, waiting=waiting,
    )


def drops_bought_extras(sub: PgAdminSubscription, target: ResellerPlan) -> bool:
    """Whether renewing onto ``target`` clears bought volume or users."""
    return (not plan_keeps_extra(target, EXTRA_GB) and int(sub.extra_gb_purchased or 0) > 0) or (
        not plan_keeps_extra(target, EXTRA_USERS) and int(sub.extra_users_purchased or 0) > 0
    )


async def _assert_target_allowed(
    session: AsyncSession, *, current: ResellerPlan | None, target: ResellerPlan, sub: PgAdminSubscription,
    profile: ResellerProfile, by_owner: bool = False, at_period_end: bool = False,
) -> None:
    """``by_owner``: the platform owner chose the package, so a different role or permissions do not refuse it.

    ``at_period_end``: the period is over when it starts, so what it used does not count.
    """
    uname = _pg_username(profile)
    relation = RELATION_OTHER if by_owner and current is None else package_relation(current, target)
    if relation == RELATION_CURRENT:
        if not is_subscription_plan(target):
            raise ValueError("تمدید فقط برای پلن اشتراک است")
    else:
        blocked = owner_blocker(current, target) if by_owner else switch_blocker(current, target)
        if blocked:
            raise ValueError(blocked)
        # Refused here, before an order is made or money moves; the renewal checks it again.
        await assert_move_fits_owner_budget(session, sub, target)
    may_shrink = drops_bought_extras(sub, target) or relation in (RELATION_DOWNGRADE, RELATION_OTHER)
    if not may_shrink and relation == RELATION_UPGRADE:
        return
    # Same-plan renew that drops extras, or a smaller/other package, must fit live usage.
    usage = await read_admin_usage(uname)
    if usage is None:
        if may_shrink:
            raise ValueError(USAGE_UNREADABLE)
        return
    added = await hand_added_in(session, uname, usage.limits)
    # The family check below covers the usage too, in words that suit the owner.
    blocked = None if by_owner or at_period_end else usage_blocker(target, sub, usage, added)
    if not blocked and relation != RELATION_CURRENT:
        need = await _family_need(session, profile, usage, count_now=True)
        blocked = _family_blocker(target, sub, usage, added, need)
    if blocked:
        raise ValueError(blocked)


def renewal_effect(result: dict) -> str:
    """One sentence on what a finished renewal did to the volume, for every screen that reports it."""
    if result.get("in_period"):
        shares = " سهم زیرنماینده‌ها همان است؛ می‌توانید از ظرفیت تازه به آن‌ها بدهید." if result.get("has_children") else ""
        return f"ظرفیت پلن جدید اعمال شد؛ تاریخ پایان و مصرف تغییری نکرد.{shares}"
    if not result.get("timed"):
        return "ظرفیت پلن جدید اعمال شد؛ زمان و مصرف تغییری نکرد."
    if result.get("usage_reset"):
        return "مصرف ادمین صفر شد؛ مصرف کاربران شما دست‌نخورده ماند."
    return "مصرف ادمین صفر نشد؛ برای بررسی با پشتیبانی تماس بگیرید."


async def renew_package(
    session: AsyncSession,
    *,
    owner: BotUser,
    profile: ResellerProfile,
    plan_id: int,
    generation: int,
    charge_wallet: bool = True,
    collected: int = 0,
    by_owner: bool = False,
    notify_owner: bool = True,
    scheduled: ScheduledTerms | None = None,
    agreed_amount: int | None = None,
    order_id: int | None = None,
) -> dict:
    """Renew into ``plan_id`` (the current package or an allowed one), once per shown page.

    Renewing a timed package starts its next period (time extended, the admin's volume refilled,
    customers' usage untouched). A package without time is not renewed: moving to it applies its
    capacity only. ``charge_wallet=False`` is for a paid platform order that already collected
    the money through another method. ``scheduled`` is the choice this renewal carries out.
    ``agreed_amount`` is the price the page showed: a higher one is refused, never charged.
    """
    # Expiry flips is_active off; renew must still work. Soft-deactivate while open is refused.
    await assert_shop_allows_renew(session, profile)
    if is_payg(profile):
        raise ValueError("پلن مصرفی تمدید زمانی ندارد — از شارژ کیف پول استفاده کنید")
    uname, profile_id = _pg_username(profile), int(profile.id)
    target = await session.get(ResellerPlan, int(plan_id))
    if target is None:
        raise ValueError("پلن پیدا نشد")
    current = await session.get(ResellerPlan, int(profile.plan_id)) if profile.plan_id else None
    sub = await get_or_create_subscription(session, uname)
    # renew_subscription claims this same generation atomically; a stale page fails here first.
    if int(sub.renew_generation or 0) != int(generation):
        raise ValueError(STALE_PAGE)
    if charge_wallet and _is_off_by_hand(sub, await read_admin_usage(uname)):
        raise ValueError(ADMIN_OFF)
    if charge_wallet and scheduled is None and not by_owner:
        await assert_may_change_plan(session, current=current, target=target, sub=sub, now=datetime.now(timezone.utc))
    await _assert_target_allowed(
        session, current=current, target=target, sub=sub, profile=profile, by_owner=by_owner,
        at_period_end=scheduled is not None,
    )
    changed = _is_other_package(current, target)
    if agreed_amount is not None and int(compute_renew_invoice(target, sub, moving=changed)["total"]) > int(agreed_amount):
        raise ValueError(PRICE_CHANGED)
    result = await renew_subscription(
        session,
        sub=sub,
        plan=target,
        payer=owner if charge_wallet else None,
        charge_wallet=charge_wallet,
        moving=changed,
        collected=collected,
        scheduled=scheduled,
        order_id=order_id,
    )
    return await finish_package_change(
        session, owner=owner, profile_id=profile_id, target=target, changed=changed, result=result,
        notify_owner=notify_owner,
    )


async def finish_package_change(
    session: AsyncSession, *, owner: BotUser, profile_id: int, target: ResellerPlan, changed: bool, result: dict,
    notify_owner: bool = True,
) -> dict:
    """What follows a paid and applied change: the right of the new package, and the owner's report."""
    if changed and package_lets_children(target):
        try:
            await grant_with_package(session, profile_id)
        except SQLAlchemyError:
            # The renewal is paid and applied; the owner can still turn this on for the shop.
            logger.exception("sub-representative right not granted profile=%s plan=%s", profile_id, target.id)
            await rollback_quiet(session)
    out = {**result, "plan_name": target.name, "changed": changed}
    if not notify_owner:
        return out
    try:
        from app.services.reseller_purchase_notify import notify_package_wallet_renew

        await notify_package_wallet_renew(
            session,
            buyer=owner,
            amount=int(out.get("amount") or 0),
            plan_name=target.name,
            changed=changed,
        )
    except Exception:
        logger.warning(
            "package renew owner notify failed user=%s plan=%s",
            getattr(owner, "id", None),
            getattr(target, "id", None),
            exc_info=True,
        )
    return out
