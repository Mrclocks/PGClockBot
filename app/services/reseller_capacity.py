"""Reseller capacity: renew package / buy extra volume & user slots."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, PgAdminSubscription, ResellerPlan, ResellerProfile
from app.services.billing import GB, is_payg
from app.services.db_safe import rollback_quiet
from app.services.pg_quota import extract_admin_capacity
from app.services.representative_shares import in_a_family, own_limits, shares_passed_on, total_of
from app.services.reseller_plan_extra_packs import (
    DEFAULT_EXTRA_GB_AMOUNTS,
    DEFAULT_EXTRA_USER_AMOUNTS,
    KIND_GB,
    KIND_USERS,
    active_amounts_for_plan,
)
from app.services.reseller_shop_gates import assert_shop_allows_capacity
from app.services.volume_allocation_cascade import assert_child_growth_fits

logger = logging.getLogger(__name__)

# Historic default stairs (also seeded onto plans). Prefer per-plan packs via
# ``active_amounts_for_plan`` for purchase validation.
ALLOWED_EXTRA_GB = frozenset(DEFAULT_EXTRA_GB_AMOUNTS)
ALLOWED_EXTRA_USERS = frozenset(DEFAULT_EXTRA_USER_AMOUNTS)
GENERATION_REQUIRED = "این صفحه قدیمی است؛ صفحه را دوباره باز کنید و خرید را تکرار کنید"


def plan_allows_buy_extra(plan: ResellerPlan | None) -> bool:
    """Quick-buy extras: fixed subscription plans only (not PAYG, not addon packs)."""
    if plan is None:
        return False
    if not bool(getattr(plan, "allow_buy_extra", False)):
        return False
    from app.services.billing import BILLING_MODE_PAYG
    from app.services.pg_admin_subscription import is_subscription_plan

    mode = str(getattr(plan, "billing_mode", "") or "fixed").strip().lower()
    if mode == BILLING_MODE_PAYG:
        return False
    return is_subscription_plan(plan)


def plan_extra_gb_price(plan: ResellerPlan | None) -> int:
    if plan is None:
        return 0
    return max(0, int(getattr(plan, "extra_gb_price", 0) or 0))


def plan_extra_user_price(plan: ResellerPlan | None) -> int:
    if plan is None:
        return 0
    return max(0, int(getattr(plan, "extra_user_price", 0) or 0))


def plan_renew_price(plan: ResellerPlan | None) -> int:
    """Flat renew base (legacy). Prefer compute_renew_invoice for full quote."""
    from app.services.pg_admin_subscription import renew_base_amount

    return renew_base_amount(plan)


async def load_reseller_plan(
    session: AsyncSession, profile: ResellerProfile
) -> ResellerPlan | None:
    plan_id = getattr(profile, "plan_id", None)
    if not plan_id:
        return None
    return await session.get(ResellerPlan, int(plan_id))


def _live_limit(admin: dict, kind: str) -> int:
    """The admin's live limit of one kind (bytes or users); 0 means unlimited."""
    data_limit, max_users = extract_admin_capacity(admin)
    return data_limit if kind == KIND_GB else max_users


EXTRA_FAILED_REFUNDED = "افزایش ظرفیت در پاسارگارد ناموفق بود — مبلغ بازگردانده شد"
EXTRA_OUTCOME_UNKNOWN = (
    "پاسخ پاسارگارد برای افزایش ظرفیت نرسید. خرید ثبت شده و ظرفیت با تمدید بعدی یا بررسی پشتیبانی اعمال می‌شود؛ "
    "دوباره خرید نکنید."
)


STALE_PURCHASE = "این صفحه قدیمی است یا خرید دیگری همین حالا انجام شد؛ صفحه را دوباره باز کنید"


@dataclass(slots=True)
class ExtraPurchase:
    uname: str
    amount: int
    gb: int
    users: int
    reason: str
    # The subscription's ``renew_generation`` the buyer saw; None skips the check (older callers).
    generation: int | None = None
    # The limit recorded before this purchase, used when somebody removed it on the panel by hand.
    recorded: int = 0

    @property
    def kind(self) -> str:
        return KIND_GB if self.gb else KIND_USERS


async def _claim_generation(session: AsyncSession, purchase: ExtraPurchase) -> None:
    """Atomically move the subscription past the generation the buyer saw, so a repeated tap buys once.

    The claim shares the transaction of the debit: it is committed with the charge or rolled back with it.
    """
    if purchase.generation is None:
        return
    from app.services.pg_admin_subscription import get_or_create_subscription

    await get_or_create_subscription(session, purchase.uname)
    claimed = await session.execute(
        update(PgAdminSubscription)
        .where(
            PgAdminSubscription.pg_username == purchase.uname,
            PgAdminSubscription.renew_generation == int(purchase.generation),
        )
        .values(renew_generation=PgAdminSubscription.renew_generation + 1)
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:
        raise ValueError(STALE_PURCHASE)


def _panel_rejected(exc: Exception) -> bool:
    """True only when the panel answered with a refusal, so nothing was changed there."""
    from app.services.pasarguard import PasarGuardError

    status = getattr(exc, "status_code", None) if isinstance(exc, PasarGuardError) else None
    return status is not None and 400 <= int(status) < 500


async def revert_extras(session: AsyncSession, purchase: ExtraPurchase) -> None:
    """Forget the extra a refused purchase had recorded (the caller commits)."""
    from app.services.pg_admin_subscription import get_subscription

    await rollback_quiet(session)
    sub = await get_subscription(session, purchase.uname)
    if sub is not None:
        sub.extra_gb_purchased = max(0, int(sub.extra_gb_purchased or 0) - purchase.gb)
        sub.extra_users_purchased = max(0, int(sub.extra_users_purchased or 0) - purchase.users)


async def _refund_extra(session: AsyncSession, user: BotUser, purchase: ExtraPurchase) -> None:
    from app.services.wallet import credit_wallet

    await revert_extras(session, purchase)
    await credit_wallet(session, user, purchase.amount, reason=purchase.reason.replace(":", "_refund:", 1), commit=False)
    await session.commit()


class PanelRaiseRefused(Exception):
    """The panel refused (or could not be read before) a limit raise, so it changed nothing."""


class PanelRaiseUnknown(Exception):
    """The panel's answer to a limit raise did not arrive; it may have been applied."""


UNLIMITED_ALREADY = {
    KIND_GB: "حجم شما همین حالا نامحدود است؛ خرید حجم لازم نیست",
    KIND_USERS: "تعداد کاربر شما همین حالا نامحدود است؛ خرید کاربر لازم نیست",
}


async def assert_kind_is_limited(session: AsyncSession, offer: CapacityOffer) -> None:
    """Refuse extra volume or users for an admin that has no limit: it would pay to become limited.

    A panel that cannot be read here refuses nothing; the purchase itself reads it again.
    """
    from app.services.pasarguard import get_pg
    from app.services.pg_admin_subscription import get_subscription

    kind = KIND_GB if offer.gb else KIND_USERS
    sub = await get_subscription(session, offer.uname)
    if getattr(total_of(sub), kind) > 0 or (sub is not None and await _plan_limit(session, sub, kind) > 0):
        return
    try:
        admin = await get_pg().get_admin(offer.uname)
    except Exception:
        logger.warning("extra capacity: limits of admin %s unreadable", offer.uname, exc_info=True)
        return
    if isinstance(admin, dict) and admin and not _live_limit(admin, kind):
        raise ValueError(UNLIMITED_ALREADY[kind])


def _with_recorded_limit(admin: dict, purchase: ExtraPurchase) -> dict:
    """The admin as if its recorded limit were live, so the extra is added to it instead of to nothing."""
    if purchase.kind == KIND_GB:
        return {**admin, "data_limit": purchase.recorded * GB}
    return {**admin, "max_users": purchase.recorded}


async def raise_admin_limit(purchase: ExtraPurchase, apply: Callable[[Any, dict], Awaitable[int]]) -> int:
    """Read the admin and raise its live limit with ``apply``; the caller settles the money."""
    from app.services.pasarguard import get_pg

    pg = get_pg()
    try:
        admin = await pg.get_admin(purchase.uname)
    except Exception as exc:
        logger.warning("extra capacity: reading admin failed admin=%s", purchase.uname, exc_info=True)
        raise PanelRaiseRefused(EXTRA_FAILED_REFUNDED) from exc
    if not isinstance(admin, dict) or not admin:
        raise PanelRaiseRefused("ادمین پاسارگارد یافت نشد — مبلغ بازگردانده شد")
    if purchase.recorded > 0 and not _live_limit(admin, purchase.kind):
        admin = _with_recorded_limit(admin, purchase)
    try:
        return await apply(pg, admin)
    except Exception as exc:
        if _panel_rejected(exc):
            logger.warning("extra capacity refused by panel admin=%s", purchase.uname, exc_info=True)
            raise PanelRaiseRefused(EXTRA_FAILED_REFUNDED) from exc
        logger.error("extra capacity outcome unknown admin=%s reason=%s", purchase.uname, purchase.reason, exc_info=True)
        raise PanelRaiseUnknown from exc


async def _plan_limit(session: AsyncSession, sub: PgAdminSubscription, kind: str) -> int:
    from app.services.pg_admin_subscription import resolve_subscription_plan_id

    plan_id = await resolve_subscription_plan_id(session, sub)
    plan = await session.get(ResellerPlan, int(plan_id)) if plan_id else None
    return max(0, int(getattr(plan, f"included_{kind}", 0) or 0)) if plan is not None else 0


async def _heal_recorded_users(session: AsyncSession, sub: PgAdminSubscription, live_users: int) -> None:
    """Give an old row without a recorded user cap the one in force, or the extra would become the whole cap."""
    if int(sub.base_users or 0) > 0:
        return
    if live_users <= 0:
        sub.base_users = await _plan_limit(session, sub, KIND_USERS)
    elif not await in_a_family(session, sub.pg_username):
        sub.base_users = max(0, live_users - int(sub.extra_users_purchased or 0))


async def align_record_before_extra(session: AsyncSession, purchase: ExtraPurchase) -> None:
    """Align the recorded limits with the live panel (or plan) before extras are recorded.

    Capacity already on the panel but missing from the subscription would otherwise leave the sales
    gate on the old package size. Live wins when readable; otherwise a still-zero base falls back to
    the plan. ``purchase.recorded`` becomes the admin's own limit before this purchase.
    """
    from app.services.pasarguard import get_pg
    from app.services.pg_admin_subscription import get_or_create_subscription, heal_total_from_live

    sub = await get_or_create_subscription(session, purchase.uname)
    try:
        admin = await get_pg().get_admin(purchase.uname)
    except Exception:
        logger.warning(
            "extra capacity: could not read panel to heal capacity admin=%s", purchase.uname, exc_info=True,
        )
        admin = None
    data_limit, live_users = extract_admin_capacity(admin if isinstance(admin, dict) else None)
    if data_limit >= GB:
        await heal_total_from_live(session, sub, data_limit // GB)
    elif int(sub.base_gb or 0) <= 0:
        sub.base_gb = await _plan_limit(session, sub, KIND_GB)
    if purchase.users:
        await _heal_recorded_users(session, sub, live_users)
    own = own_limits(total_of(sub), await shares_passed_on(session, purchase.uname))
    purchase.recorded = getattr(own, purchase.kind)


async def apply_paid_extra(
    session: AsyncSession,
    *,
    user: BotUser,
    purchase: ExtraPurchase,
    apply: Callable[[Any, dict], Awaitable[int]],
) -> int:
    """Charge and record the extra, commit, then raise the panel limit with ``apply``.

    The purchase is committed before the panel call so a crash cannot lose the charge
    or the recorded extra. A refusal from the panel refunds; a timeout or transport
    error keeps the purchase, because the panel may already have applied it, and the
    next capacity sync from the subscription applies it again.
    """
    from app.services.pg_admin_subscription import (
        get_subscription,
        heal_total_from_live,
        record_unit_extra,
    )
    from app.services.wallet import debit_wallet

    await _claim_generation(session, purchase)
    await debit_wallet(session, user, purchase.amount, reason=purchase.reason, commit=False)
    await align_record_before_extra(session, purchase)
    await record_unit_extra(session, pg_username=purchase.uname, gb=purchase.gb, users=purchase.users)
    await session.commit()

    try:
        new_limit = await raise_admin_limit(purchase, apply)
    except PanelRaiseRefused as exc:
        await _refund_extra(session, user, purchase)
        raise ValueError(str(exc)) from exc
    except PanelRaiseUnknown as exc:
        raise ValueError(EXTRA_OUTCOME_UNKNOWN) from exc
    if purchase.gb and new_limit:
        sub = await get_subscription(session, purchase.uname)
        if sub is not None and await heal_total_from_live(session, sub, int(new_limit) // int(GB)):
            await session.commit()
    return new_limit


def volume_raiser(uname: str, gb: int) -> Callable[[Any, dict], Awaitable[int]]:
    """Panel write that adds ``gb`` to the admin's live data limit."""

    async def raise_volume(pg, admin: dict) -> int:
        new_limit = _live_limit(admin, KIND_GB) + gb * GB
        await pg.modify_admin(uname, {"data_limit": int(new_limit)})
        return new_limit

    return raise_volume


def users_raiser(uname: str, count: int) -> Callable[[Any, dict], Awaitable[int]]:
    """Panel write that adds ``count`` to the admin's live user cap."""

    async def raise_users(pg, admin: dict) -> int:
        new_max = _live_limit(admin, KIND_USERS) + count
        overrides = (
            dict(admin.get("permission_overrides") or {})
            if isinstance(admin.get("permission_overrides"), dict)
            else {}
        )
        overrides["max_users"] = int(new_max)
        await pg.modify_admin(uname, {"permission_overrides": overrides, "max_users": int(new_max)})
        return new_max

    return raise_users


@dataclass(frozen=True, slots=True)
class CapacityOffer:
    """One validated capacity purchase: what it adds, what it costs, and which admin gets it."""

    uname: str
    gb: int
    users: int
    price: int
    reason: str

    def raiser(self) -> Callable[[Any, dict], Awaitable[int]]:
        return volume_raiser(self.uname, self.gb) if self.gb else users_raiser(self.uname, self.users)

    def purchase(self, generation: int | None = None) -> ExtraPurchase:
        return ExtraPurchase(
            uname=self.uname, amount=self.price, gb=self.gb, users=self.users, reason=self.reason, generation=generation,
        )


UNIT_TEXTS = {
    KIND_GB: ("حجم", plan_extra_gb_price, "reseller_extra_gb"),
    KIND_USERS: ("کاربر", plan_extra_user_price, "reseller_extra_users"),
}


def unit_offer(
    profile: ResellerProfile,
    plan: ResellerPlan | None,
    kind: str,
    amount: object,
    *,
    allowed_amounts: frozenset[int] | None = None,
) -> CapacityOffer:
    """Validate a quick-buy of ``amount`` GB or users; raises ``ValueError`` with a message that is safe to show.

    ``allowed_amounts`` must be the active stairs for this plan (from
    ``active_amounts_for_plan``). When omitted, only the historic defaults are
    accepted — callers that have a session should pass the plan's list.

    Does not check subscription clock or shop activity — callers that take money must
    ``assert_shop_allows_capacity`` (wallet extras and capacity orders).
    """
    if kind not in UNIT_TEXTS:
        raise ValueError("نوع خرید نامعتبر است")
    noun, price_of, reason = UNIT_TEXTS[kind]
    if not plan_allows_buy_extra(plan):
        raise ValueError(f"این پلن امکان خرید {noun} اضافه ندارد")
    if is_payg(profile):
        raise ValueError(f"خرید {noun} اضافه برای پلن PAYG فعال نیست")
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise ValueError(f"مقدار {noun} نامعتبر است")
    allowed = allowed_amounts if allowed_amounts is not None else (
        ALLOWED_EXTRA_GB if kind == KIND_GB else ALLOWED_EXTRA_USERS
    )
    if amount not in allowed:
        raise ValueError(f"مقدار {noun} مجاز نیست")
    unit_price = price_of(plan)
    if unit_price <= 0:
        raise ValueError(f"قیمت {noun} اضافه برای این پلن تعریف نشده است")
    uname = (profile.pg_admin_username or "").strip()
    if not uname:
        raise ValueError("ادمین پاسارگارد برای این نماینده تنظیم نشده است")
    return CapacityOffer(
        uname=uname, gb=amount if kind == KIND_GB else 0, users=amount if kind == KIND_USERS else 0,
        price=unit_price * amount, reason=f"{reason}:{amount}:{uname}",
    )


async def unit_offer_for_plan(
    session: AsyncSession,
    profile: ResellerProfile,
    plan: ResellerPlan | None,
    kind: str,
    amount: object,
) -> CapacityOffer:
    """Like ``unit_offer`` but loads this plan's pack whitelist from the database."""
    try:
        plan_id = int(getattr(plan, "id", 0) or 0) if plan is not None else 0
    except (TypeError, ValueError):
        plan_id = 0
    allowed = (
        await active_amounts_for_plan(session, plan_id, kind)
        if plan_id > 0
        else (ALLOWED_EXTRA_GB if kind == KIND_GB else ALLOWED_EXTRA_USERS)
    )
    return unit_offer(profile, plan, kind, amount, allowed_amounts=allowed)


def _require_generation(generation: object) -> int:
    """Wallet extras always claim a generation so a double tap cannot charge twice."""
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 0:
        raise ValueError(GENERATION_REQUIRED)
    return int(generation)


async def buy_offer(
    session: AsyncSession, *, user: BotUser, offer: CapacityOffer, generation: int | None = None,
) -> int:
    """Pay ``offer`` from the owner's wallet and raise the admin's live limit; returns the new limit."""
    await assert_kind_is_limited(session, offer)
    # Before the charge and the panel call; the parent stays locked until this purchase commits.
    await assert_child_growth_fits(session, pg_username=offer.uname, add_gb=offer.gb)
    new_limit = await apply_paid_extra(
        session, user=user, purchase=offer.purchase(generation), apply=offer.raiser(),
    )
    try:
        from app.services.reseller_purchase_notify import (
            notify_capacity_wallet_purchase,
            pack_name_for_offer_reason,
        )

        pack_name = await pack_name_for_offer_reason(session, offer.reason)
        await notify_capacity_wallet_purchase(
            session,
            buyer=user,
            amount=int(offer.price),
            gb=int(offer.gb),
            users=int(offer.users),
            pack_name=pack_name,
        )
    except Exception:
        logger.warning(
            "capacity purchase owner notify failed user=%s reason=%s",
            getattr(user, "id", None),
            offer.reason,
            exc_info=True,
        )
    return new_limit


async def buy_extra_gb(
    session: AsyncSession,
    *,
    user: BotUser,
    profile: ResellerProfile,
    plan: ResellerPlan,
    gb: int,
    generation: int,
) -> dict[str, Any]:
    """Buy unit GB from the shop wallet; ``generation`` is required (bot, web, Mini App)."""
    await assert_shop_allows_capacity(session, profile)
    offer = await unit_offer_for_plan(session, profile, plan, KIND_GB, gb)
    new_limit = await buy_offer(
        session, user=user, offer=offer, generation=_require_generation(generation),
    )
    return {"gb": offer.gb, "amount": offer.price, "data_limit": new_limit}


async def buy_extra_users(
    session: AsyncSession,
    *,
    user: BotUser,
    profile: ResellerProfile,
    plan: ResellerPlan,
    count: int,
    generation: int,
) -> dict[str, Any]:
    """Buy unit user slots from the shop wallet; ``generation`` is required (bot, web, Mini App)."""
    await assert_shop_allows_capacity(session, profile)
    offer = await unit_offer_for_plan(session, profile, plan, KIND_USERS, count)
    new_max = await buy_offer(
        session, user=user, offer=offer, generation=_require_generation(generation),
    )
    return {"users": offer.users, "amount": offer.price, "max_users": new_max}


async def admin_adjust_reseller_subscription(
    session: AsyncSession,
    profile: ResellerProfile,
    *,
    extra_days: int = 0,
    extra_gb: int = 0,
) -> dict[str, Any]:
    """Owner-admin free adjust — thin wrapper over pg_admin_subscription."""
    from app.services.pg_admin_subscription import admin_adjust_reseller_subscription as _adjust

    return await _adjust(
        session, profile, extra_days=extra_days, extra_gb=extra_gb
    )
