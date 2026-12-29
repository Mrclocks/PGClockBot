from __future__ import annotations

import json
import logging
import math
import re
import secrets
import string
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

import httpx
from sqlalchemy import ColumnElement, select, update
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.services.auto_renew_offer import queue_auto_renew_offer
from app.services.custom_plans import discard_unsold_custom_plan
from app.services.category_sales import (
    CUSTOM_PLAN_UNCONFIGURED,
    CustomLink,
    CustomTerms,
    category_wholesale_ui,
    custom_link,
    custom_scope,
    custom_terms,
)
from app.services.db_safe import rollback_and_reload, rollback_quiet
from app.services.panel_identity import for_service, mark_replaced_services
from app.services.panel_user_note import build_panel_user_note
from app.services.stale_receipts import ORDER_CLOSED_TEXT, STALE_RECEIPT_NOTE
from app.services.funnel_events import STEP_DELIVERED, STEP_RECEIPT, record_order_funnel
from app.services.catalog_pricing import PriceTarget, active_discounts, annotate_prices, assert_expected_price, displayed_quote, quote_price, quote_product, sale_price
from app.db.models import (
    BotUser,
    ChargeCode,
    DiscountCode,
    Order,
    OrderStatus,
    Payment,
    PaymentMethod,
    PaymentStatus,
    Plan,
    ResellerProfile,
    TrialClaim,
    UserService,
    WalletTransaction,
    ResellerCharge,
)
from app.services.order_payment_claims import SUPERSEDED_NOTE, close_unpaid_payments, reopen_undelivered_order
from app.services.open_psp_checkouts import open_psp_checkouts, reusable_psp_payment
from app.services.payment_limits import assert_open_topup_room
from app.services.moved_purchases import bought_in_old_bot
from app.services.deposit_ledger import DepositReuse, assert_deposit_unused, count_deposit, uncount_deposit
from app.services.payment_decision_audit import ACTION_APPROVE, ACTION_REJECT, record_payment_decision, reviewer_label
from app.services.customer_trust import record_approval, record_rejection
from app.services.trust_limits import assert_method_open, block_after_fakes
from app.services.delivery_recovery_policy import DELIVERING_STALE_AFTER, DELIVERY_IN_PROGRESS
from app.services.pg_link_watchdog import panel_is_silent
from app.services.pg_read_resilience import outside_web_read_budget, web_read_budget
from app.services.pasarguard import (
    PasarGuardError,
    explain_missing_group,
    extract_sub_token,
    get_pg,
    parse_group_ids,
    user_subscription_url,
)
from app.services.purchase_contact import CONTACT_REQUIRED_MESSAGE, purchase_contact_needed, require_purchase_contact
from app.services.plan_change_notes import WAY_FRESH, change_way, is_plan_change, renewal_label
from app.services.plan_change_terms import change_result, is_in_period
from app.services.plan_hwid import make_room_for_device_limit, plan_hwid_value, template_followup_payload
from app.services.plan_start import delivery_on_hold, delivery_wait_seconds
from app.services.plan_panel_groups import assert_panel_assigned_group, plan_uses_panel_groups
from app.services.random_discounts import apply_random_discount
from app.services.order_discounts import record_code_discount, release_order_discounts
from app.services.discount_rules import apply_automatic_discounts, release_rule_discount, replace_rule_with_code
from app.services.trial_guard import assert_trial_account_age
from app.services.shop_membership import ensure_member
from app.services.cashback import grant_after_delivery
from app.services.cashback_gifts import gift_after_delivery as cashback_gift_after_delivery
from app.services.referral_gifts import gift_after_delivery
from app.services.gift_plans import is_gift_order
from app.services.referral_rewards import reward_after_delivery
from app.services.coupon_programs import issue_after_delivery, issue_referral_reward
from app.services.cashback_topup import grant_after_topup
from app.services.reward_followups import FollowupKind, close_followup, open_followup
from app.services.payg_gate import (
    SHORTFALL_FOR_CUSTOMER,
    assert_shop_can_afford,
    charge_shop_change,
    finish_charge,
    read_template_volume,
    settle_failed_charge,
    shop_charges_at_creation,
)
from app.services.payg_pricing import ChargeEvent, ServiceChange
from app.services.provision_gate import (
    ProvisionBoundError,
    ProvisionError,
    ProvisionUnreadable,
    ShopCannotDeliver,
    assert_provision_create,
    assert_provision_renew,
    hold_plan_create,
    hold_user_change,
    settle_failed_hold,
    template_limit_if_gated,
    volume_now,
)
from app.services.referral_scope import is_referral_of_shop
from app.services.volume_allocation import (
    CUSTOMER_UNAVAILABLE_MSG,
    HeldVolume,
    VolumeAllocationError,
    assert_shop_may_sell,
    assert_volume_delta_allowed,
    grant_volume_hold,
    is_hard_panel_rejection,
    shop_is_gated,
)
from app.services.refused_sales import note_refused_sale
from app.services.receipt_reject_reasons import CODE_FAKE, STAFF_CLEANUP, RejectReason
from app.services.shop_scope import payment_shop_id
from app.services.staff_audit import StaffActor
from app.services.switched_off import DISABLED, is_switched_off
from app.services.service_period import clear_period_start, record_period_start
from app.services.wallet import credit_wallet, debit_wallet

logger = logging.getLogger(__name__)

# How long a checkout waits for the panel's answer about the shop before it goes on without it.
SALE_CHECK_SECONDS = 6.0
# A wallet purchase delivers at once, so a panel silent for this long is refused before any debit.
WALLET_PANEL_CHECK_SECONDS = 5.0
PANEL_SILENT_FOR_CUSTOMER = "ارتباط با سرور برقرار نشد؛ مبلغی از کیف پول کم نشد. چند دقیقهٔ دیگر دوباره تلاش کنید"


def _order_note(order: Order | None) -> str:
    return ((order.note if order else None) or "").strip()


def is_mutation_order_note(note: str | None) -> bool:
    """True when ``service_id`` is a target to mutate, not a newly minted service."""
    n = (note or "").strip()
    return (
        n.startswith("renew:")
        or n.startswith("reseller_app:")
        or n.startswith("svc_addon:")
        or n.startswith("res_cap:")
        or n.startswith("res_pkg:")
    )


def is_addon_order_note(note: str | None) -> bool:
    return (note or "").strip().startswith("svc_addon:")


def _delivers_to_panel_user(order: Order) -> bool:
    """True when delivery creates or changes a customer's panel user, unlike a representative's own orders."""
    return not _order_note(order).startswith(("reseller_app:", "res_cap:", "res_pkg:"))


@outside_web_read_budget
async def fulfill_paid_order(
    session: AsyncSession, order: Order, *, attempt: DeliveryAttempt | None = None
) -> Order:
    """Route a PAID order to renew / addon / reseller_app / new-mint delivery.

    Callers that previously used ``deliver_order`` for PAID recovery must use
    this helper — addon/renew orders already have ``service_id`` set and
    ``deliver_order`` would falsely seal them as delivered.
    """
    note = _order_note(order)
    if note.startswith("reseller_app:"):
        from app.services.resellers import settle_application_order

        return await settle_application_order(session, order)
    if note.startswith("renew:"):
        if not (order.service_id and order.plan_id):
            raise ValueError("سفارش تمدید ناقص است")
        service = await session.get(UserService, order.service_id)
        plan = await session.get(Plan, order.plan_id)
        if not service or not plan:
            raise ValueError("سرویس یا پلن تمدید یافت نشد")
        return await _apply_renewal_noting_outcome(
            session, order, service, plan, attempt=attempt, reset_traffic=note.endswith(":auto")
        )
    if is_addon_order_note(note):
        from app.services.service_addons import apply_service_addon

        return await apply_service_addon(session, order)
    if note.startswith("res_cap:"):
        from app.services.reseller_capacity_orders import apply_capacity_order

        return await apply_capacity_order(session, order)
    if note.startswith("res_pkg:"):
        from app.services.reseller_package_orders import apply_package_order

        return await apply_package_order(session, order)
    return await deliver_order(session, order, attempt=attempt)


async def _apply_renewal_noting_outcome(
    session: AsyncSession, order: Order, service: UserService, plan: Plan,
    *, attempt: DeliveryAttempt | None, reset_traffic: bool,
) -> Order:
    """Apply a renewal; an unknown panel outcome marks ``attempt`` so no caller refunds it."""
    from app.services.service_renewals import RenewalPendingReview

    try:
        return await apply_renewal(session, order, service, plan, reset_traffic=reset_traffic)
    except RenewalPendingReview:
        if attempt is not None:
            attempt.panel_may_hold_account = True
        raise


async def _referred_buyer(session: AsyncSession, order: Order) -> BotUser | None:
    """The buyer when ``order`` is a paid, non-trial purchase in the shop that referred them."""
    if is_mutation_order_note(_order_note(order)) or int(order.amount or 0) <= 0:
        return None
    # Prefer already-loaded relationship; never trigger async lazy-load.
    buyer = order.__dict__.get("user")
    if buyer is None:
        buyer = await session.get(BotUser, order.user_id)
    shop_id = int(order.reseller_id) if order.reseller_id else None
    # Only a purchase in the shop the referral was made in pays that shop's bonus.
    if not buyer or not is_referral_of_shop(buyer, shop_id):
        return None
    if order.plan_id:
        from app.db.models import Plan

        plan = await session.get(Plan, int(order.plan_id))
        if plan is not None and bool(getattr(plan, "is_trial", False)):
            return None
    # The old bot already settled the invitation of a customer who bought there.
    return None if await bought_in_old_bot(session, int(buyer.id), shop_id) else buyer


async def _issue_referrer_coupon(session: AsyncSession, order: Order) -> bool:
    """Best effort after delivery: the referrer's coupon for the friend's first purchase. False when it failed."""
    try:
        buyer = await _referred_buyer(session, order)
        referrer = await session.get(BotUser, int(buyer.referred_by_id)) if buyer is not None else None
    except Exception:  # noqa: BLE001 - optional reward after a committed delivery; logged and rolled back
        logger.warning("referrer coupon lookup failed order=%s", order.id, exc_info=True)
        await rollback_and_reload(session, order)
        return False
    if buyer is None or referrer is None:
        return True
    shop_id = int(order.reseller_id) if order.reseller_id else None
    return await issue_referral_reward(session, referrer=referrer, buyer=buyer, shop_id=shop_id, keep=(order,))


def _referral_bonus_idempotency_key(buyer_id: int) -> str:
    """Ledger key that lets the referrer's bonus for one invited buyer be paid at most once."""
    return f"referral_bonus:{int(buyer_id)}"


async def _maybe_pay_referral_bonus(session: AsyncSession, order: Order) -> bool:
    """Credit referrer wallet once after invitee's first successful purchase delivery.

    Reads ``referral_bonus`` from the same shop scope as the order. Credits the
    matching purse (shop wallet or platform) so shop bonuses cannot mint
    spendable platform balance. Skips renewals, reseller fees, trials, and
    zero-amount orders. Idempotent via wallet reason. False when the credit failed.
    """
    buyer = await _referred_buyer(session, order)
    if buyer is None:
        return True
    shop_id = int(order.reseller_id) if order.reseller_id else None
    from app.services.users import get_setting

    # 0 pins the platform's setting; None would read the settings of the bot in use.
    raw = await get_setting(
        session, "referral_bonus", "0", reseller_id=shop_id or 0
    )
    try:
        bonus = int(str(raw or "0").replace(",", "").strip() or "0")
    except ValueError:
        bonus = 0
    if bonus <= 0:
        return True
    reason = f"referral:{int(buyer.id)}"
    existing = (
        await session.execute(
            select(WalletTransaction.id)
            .where(
                WalletTransaction.user_id == int(buyer.referred_by_id),
                WalletTransaction.reason == reason,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing is not None:
        return True
    referrer = await session.get(BotUser, int(buyer.referred_by_id))
    if not referrer:
        return True
    buyer_id, referrer_id = int(buyer.id), int(referrer.id)  # readable after a rollback below
    try:
        # The key makes a concurrent delivery of the buyer's second order lose at the unique index
        # instead of paying the bonus twice. credit_wallet rolls the loser back, which expires the
        # order; reload it then for the loyalty and cashback steps that follow.
        await credit_wallet(
            session, referrer, bonus, reason, shop_id=shop_id,
            idempotency_key=_referral_bonus_idempotency_key(buyer_id),
        )
        if sa_inspect(order).expired_attributes:
            await session.refresh(order)
    except Exception:
        # A failed ledger write leaves the shared session unusable, and the caller goes on to the
        # loyalty and cashback steps of the same order: roll back and reload the order for them.
        logger.warning("referral bonus failed buyer=%s referrer=%s", buyer_id, referrer_id, exc_info=True)
        await rollback_and_reload(session, order)
        return False
    return True


async def _reseller_pg_link(
    session: AsyncSession, reseller_id: int | None
) -> tuple[str | None, int | None]:
    """Return (pg_admin_username, pg_role_id) for a reseller shop owner."""
    if not reseller_id:
        return None, None
    profile = (
        await session.execute(
            select(ResellerProfile).where(ResellerProfile.user_id == int(reseller_id))
        )
    ).scalar_one_or_none()
    if not profile:
        return None, None
    return (
        (profile.pg_admin_username or "").strip() or None,
        int(profile.pg_role_id) if profile.pg_role_id else None,
    )


DEFAULT_USERNAME_PATTERN = "{prefix}_{random}{suffix}"
DEFAULT_USERNAME_PREFIX = "clk"
# PasarGuard answers 409 when the username exists; nothing is created.
USERNAME_TAKEN_STATUS = 409
# Longest buyer-chosen name; a taken name keeps this length after its random ending.
CHOSEN_NAME_MAX_LENGTH = 20
# A buyer's name is stored as "ali" or, once taken, "ali-2": the "-" cannot occur in a
# valid name, so the counter stays readable; the username shows it as "ali2", before the suffix.
CHOSEN_NAME_NUMBER_SEPARATOR = "-"
FIRST_TAKEN_NAME_NUMBER = 2
NAME_FALLBACK_TRIES = 5


def _random_alnum(length: int = 8) -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def split_chosen_name(stored: str) -> tuple[str, str]:
    """``("ali", "2")`` for ``"ali-2"``; ``("ali", "")`` for a name without a number."""
    base, separator, number = stored.rpartition(CHOSEN_NAME_NUMBER_SEPARATOR)
    if separator and base and number.isdigit():
        return base, number
    return stored, ""


def chosen_name_in_username(stored: str) -> str:
    """The part of the username a stored name fills: ``"ali2"`` for ``"ali-2"``."""
    base, number = split_chosen_name(stored)
    return f"{base}{number}"


def chosen_name_variant(name: str) -> str:
    """The buyer's name with the next number ("ali" -> "ali-2" -> "ali-3"), for when it is taken."""
    base, number = split_chosen_name(name)
    next_number = str(int(number) + 1 if number else FIRST_TAKEN_NAME_NUMBER)
    keep = CHOSEN_NAME_MAX_LENGTH - len(CHOSEN_NAME_NUMBER_SEPARATOR) - len(next_number)
    return f"{base[:keep]}{CHOSEN_NAME_NUMBER_SEPARATOR}{next_number}"


PG_USERNAME_MIN_LENGTH = 3
PG_USERNAME_MAX_LENGTH = 32
_PG_USERNAME_ALLOWED = frozenset(string.ascii_letters + string.digits + "_")
# PasarGuard refuses two special characters in a row («a__b») with HTTP 422.
_REPEATED_SEPARATORS = re.compile(r"_{2,}")


def _single_separators(name: str) -> str:
    return _REPEATED_SEPARATORS.sub("_", name).strip("_")


def _sanitize_naming_username(raw: str | None, *, fallback: str) -> str:
    """Strip @ and keep only characters the panel accepts in usernames."""
    cleaned = "".join(
        ch for ch in (raw or "").strip().lstrip("@") if ch in _PG_USERNAME_ALLOWED
    )
    return cleaned or fallback


def _fit_panel_username(built: str, *, keep_unique: bool) -> str:
    """Coerce a rendered pattern into the panel's ``[A-Za-z0-9_]{3,32}`` format, one «_» at a time.

    Admin patterns can contain ``.``/``-``/spaces or a fractional ``{plan_volume}``
    (``0.5``), and ``{username}`` alone can be too short; the panel rejects those
    with HTTP 422. A random tail keeps names unique when the pattern has no
    per-purchase variable.
    """
    name = "".join(ch if ch in _PG_USERNAME_ALLOWED else "_" for ch in built.strip())
    # Replaced characters next to a separator, a Telegram username such as «ali__x» or an empty
    # {prefix}/{suffix} leave «__» or a dangling «_»; the panel refuses the first.
    name = _single_separators(name)
    if keep_unique:
        name = f"{name}_{_random_alnum(4)}" if name else _random_alnum(8)
    if len(name) > PG_USERNAME_MAX_LENGTH:
        tail = name[-8:]
        # The cut can put a separator on both sides of the join.
        name = _single_separators(name[: PG_USERNAME_MAX_LENGTH - len(tail)] + tail)
    if not name:
        name = _random_alnum(8)
    elif len(name) < PG_USERNAME_MIN_LENGTH:
        name = f"{name}_{_random_alnum(PG_USERNAME_MIN_LENGTH)}"[:PG_USERNAME_MAX_LENGTH]
    return name


def _random_username(
    prefix: str = DEFAULT_USERNAME_PREFIX,
    suffix: str = "",
    pattern: str | None = None,
    *,
    user_id: str | int | None = None,
    username: str | None = None,
    plan_volume: str = "unlimited",
    plan_unit: str = "GB",
    chosen_name: str | None = None,
) -> str:
    """Build a PG username from prefix/suffix or an optional pattern.

    Pattern placeholders come from the shared naming-domain catalog.

    ``user_id`` fills ``{id}``. For order delivery callers pass ``order.id``
    (matches UI / message_variables catalog: شناسه سفارش).  That value must
    not be used as a ``BotUser`` primary key — pass ``buyer_id`` / ``user``
    separately for ``{username}``.
    """
    random_part = chosen_name or _random_alnum(8)
    id_part = "" if user_id is None else str(user_id)
    prefix = (prefix or "").strip()
    suffix = suffix or ""
    if chosen_name and "{random}" not in (pattern or ""):
        # A pattern without {random} would drop the buyer's name; use the default shape.
        pattern = DEFAULT_USERNAME_PATTERN
    if pattern and pattern.strip():
        from app.services.message_variables import DOMAIN_NAMING, render_message_template

        built = render_message_template(
            pattern,
            domain=DOMAIN_NAMING,
            prefix=prefix,
            random=random_part,
            suffix=suffix,
            id=id_part,
            username=_sanitize_naming_username(username, fallback=id_part),
            plan_volume=plan_volume,
            plan_unit=plan_unit,
            html=False,
        ).strip()
        if built and "{" not in built:
            is_per_purchase = "{random}" in pattern or "{id}" in pattern
            return _fit_panel_username(built, keep_unique=not is_per_purchase)
    base = f"{prefix}_{random_part}" if prefix else random_part
    return _fit_panel_username(f"{base}{suffix}" if suffix else base, keep_unique=False)


def resolve_username_naming(
    settings: dict[str, str],
    *,
    plan_prefix: str | None = None,
    plan_suffix: str | None = None,
    plan_pattern: str | None = None,
) -> tuple[str, str, str]:
    """Merge optional per-plan overrides with global settings.

    Empty / None plan fields inherit the matching global setting. A global
    prefix the admin saved as empty means "no prefix"; the built-in default
    applies only when the setting was never stored.
    """

    def _pick(plan_val: str | None, key: str, default: str) -> str:
        raw = (plan_val or "").strip()
        if raw:
            return raw
        return (settings.get(key) or default).strip() or default

    plan_prefix_value = (plan_prefix or "").strip()
    if plan_prefix_value:
        prefix = plan_prefix_value
    else:
        prefix = str(settings.get("pg_username_prefix", DEFAULT_USERNAME_PREFIX) or "").strip()
    suffix = _pick(plan_suffix, "pg_username_suffix", "")
    pattern = _pick(
        plan_pattern,
        "pg_username_pattern",
        "{prefix}_{random}{suffix}",
    ) or "{prefix}_{random}{suffix}"
    if not pattern.strip():
        pattern = (settings.get("pg_username_vars") or "").strip() or "{prefix}_{random}{suffix}"
    return prefix, suffix, pattern


def naming_from_plan(plan: object | None) -> tuple[str | None, str | None, str | None]:
    if plan is None:
        return None, None, None
    return (
        getattr(plan, "pg_username_prefix", None),
        getattr(plan, "pg_username_suffix", None),
        getattr(plan, "pg_username_pattern", None),
    )


def parse_naming_form(
    form,
    *,
    prefix_key: str = "pg_username_prefix",
    suffix_key: str = "pg_username_suffix",
    pattern_key: str = "pg_username_pattern",
) -> tuple[str | None, str | None, str | None]:
    """Read naming fields from a web form; blank → None (inherit global)."""

    def _one(key: str, maxlen: int) -> str | None:
        raw = str(form.get(key) or "").strip()[:maxlen]
        return raw or None

    return _one(prefix_key, 64), _one(suffix_key, 64), _one(pattern_key, 255)


async def generate_pg_username(
    session: AsyncSession,
    *,
    user_id: int | None = None,
    buyer_id: int | None = None,
    plan: object | None = None,
    plan_prefix: str | None = None,
    plan_suffix: str | None = None,
    plan_pattern: str | None = None,
    reseller_id: int | None = None,
    user: BotUser | None = None,
    chosen_name: str | None = None,
) -> str:
    """Generate a Pasarguard username using plan overrides when set, else globals.

    ``chosen_name`` (the buyer's validated name) takes the place of ``{random}``.

    ``user_id`` fills ``{id}`` (order id on delivery; bot-user id on manual
    assign).  ``buyer_id`` / ``user`` resolve ``{username}`` — never look up
    ``BotUser`` by the naming ``{id}`` value when ``buyer_id`` is set.
    """
    from app.services.users import get_all_settings

    ui = await get_all_settings(session, reseller_id=reseller_id)
    if plan is not None and plan_prefix is None and plan_suffix is None and plan_pattern is None:
        plan_prefix, plan_suffix, plan_pattern = naming_from_plan(plan)
    prefix, suffix, pattern = resolve_username_naming(
        ui,
        plan_prefix=plan_prefix,
        plan_suffix=plan_suffix,
        plan_pattern=plan_pattern,
    )
    # Prefer explicit buyer PK / preloaded buyer; fall back to user_id only when
    # buyer_id is omitted (manual-assign path where user_id is BotUser.id).
    if user is None and "{username}" in pattern:
        lookup_pk = buyer_id if buyer_id is not None else user_id
        if lookup_pk is not None:
            user = await session.get(BotUser, lookup_pk)
    volume = getattr(plan, "data_limit_gb", None)
    fallback_id = "" if user_id is None else str(user_id)
    tg_fallback = str(getattr(user, "telegram_id", None) or fallback_id)
    return _random_username(
        prefix=prefix,
        suffix=suffix,
        pattern=pattern,
        user_id=user_id,
        username=getattr(user, "username", None) or tg_fallback,
        plan_volume=f"{volume:g}" if volume is not None and volume > 0 else "unlimited",
        # The number of a taken name ends the name, so the shop's suffix still closes the username.
        chosen_name=chosen_name_in_username(chosen_name) if chosen_name else None,
    )


async def list_active_plans(
    session: AsyncSession,
    *,
    include_trial: bool = True,
    reseller_id: int | None = None,
) -> list[Plan]:
    """Active shop catalog.

    On a reseller-owned bot (or when reseller_id is passed), only that reseller's
    plans are returned. On the platform bot, only admin/platform plans.
    """
    from app.services.users import current_shop_reseller_id

    rid = reseller_id if reseller_id is not None else current_shop_reseller_id()
    q = select(Plan).where(Plan.is_active.is_(True))
    if rid:
        q = q.where(Plan.owner_reseller_id == rid)
    else:
        q = q.where(Plan.owner_reseller_id.is_(None))
    q = q.order_by(Plan.sort_order, Plan.id)
    result = await session.execute(q)
    plans = list(result.scalars().all())
    if not include_trial:
        plans = [p for p in plans if not p.is_trial]
    await annotate_prices(session, plans, shop_id=rid)
    return plans


async def get_plan(session: AsyncSession, plan_id: int) -> Optional[Plan]:
    return await session.get(Plan, plan_id)


async def get_catalog_plan(session: AsyncSession, plan_id: int) -> Optional[Plan]:
    """Plan visible in the current shop bot context (tenant-scoped)."""
    from app.services.users import current_shop_reseller_id

    plan = await session.get(Plan, plan_id)
    if not plan:
        return None
    shop_rid = current_shop_reseller_id()
    if shop_rid:
        if int(plan.owner_reseller_id or 0) != int(shop_rid):
            return None
    elif plan.owner_reseller_id is not None:
        return None
    await quote_product(session, plan, shop_id=shop_rid)
    return plan


def is_customer_order_in_current_shop(order: Order | None, user_id: int) -> bool:
    """True when the order is this customer's and was placed in the bot being used.

    A payment button can outlive the bot it was shown in; paying from another
    shop's bot would send the money to that shop's card, gateway or review queue.
    """
    return (
        order is not None
        and int(order.user_id) == int(user_id)
        and int(order.reseller_id or 0) == int(_shop_reseller_id() or 0)
    )


def _shop_reseller_id() -> int | None:
    """Always attribute orders to the current shop bot, never sticky user.reseller_id."""
    from app.services.users import current_shop_reseller_id

    rid = current_shop_reseller_id()
    return int(rid) if rid else None


def _legacy_code_shop(order: Order | None) -> int | None:
    """The shop a legacy ``DiscountCode`` would discount; those codes have no shop and are the platform's."""
    if order is not None:
        return int(order.reseller_id) if order.reseller_id else None
    return _shop_reseller_id()


async def apply_discount(session: AsyncSession, code: str | None, amount: int, *, order: Order | None = None) -> tuple[int, str | None]:
    """Read-only discount preview (does not consume uses)."""
    if not code:
        return 0, None
    normalized = "".join(code.split()).upper()
    gift = (await session.execute(select(ChargeCode).where(ChargeCode.code == normalized))).scalar_one_or_none()
    if gift:
        from app.services.gift_codes import preview_gift_discount

        return await preview_gift_discount(session, gift, amount, order=order, shop_id=_shop_reseller_id())
    if _legacy_code_shop(order) is not None:
        return 0, None
    result = await session.execute(
        select(DiscountCode).where(DiscountCode.code == normalized, DiscountCode.is_active.is_(True))
    )
    row = result.scalar_one_or_none()
    if not row:
        return 0, None
    if row.max_uses is not None and row.used_count >= row.max_uses:
        return 0, None
    discount = int(amount * row.percent / 100)
    return discount, row.code


async def apply_discount_to_order(
    session: AsyncSession,
    order: Order,
    code: str | None,
) -> Order:
    """Reserve a discount code onto a still-payable order (consumes one use)."""
    if await apply_random_discount(session, order, code=code):
        await session.commit()
        await session.refresh(order)
        return order
    # Only before a payment method is locked in — otherwise Payment.amount drifts.
    if order.status not in {
        OrderStatus.PENDING.value,
        OrderStatus.REJECTED.value,
    }:
        raise ValueError("این سفارش قابل تخفیف نیست")
    if order.discount_code:
        raise ValueError("روی این سفارش قبلاً تخفیف اعمال شده")
    normalized = "".join((code or "").split()).upper()
    async with session.begin_nested():
        # Serialize two discount submissions for the same payable order.
        claim = await session.execute(update(Order).where(
            Order.id == order.id, Order.discount_code.is_(None),
            Order.status.in_((OrderStatus.PENDING.value, OrderStatus.REJECTED.value)),
        ).values(amount=Order.amount).execution_options(synchronize_session=False))
        if claim.rowcount != 1:
            raise ValueError("این سفارش قابل تخفیف نیست یا قبلاً تخفیف گرفته است")
        await session.refresh(order)
        base = int(order.amount) + int(order.discount_amount or 0)
        if normalized.startswith("LOY"):
            from app.services.loyalty import reserve_loyalty_discount

            discount, used_code = await reserve_loyalty_discount(
                session, user_id=int(order.user_id), code=normalized,
                order=order, base_amount=base,
            )
        else:
            discount, used_code = await _reserve_discount_code(session, code, base, order=order)
        if not used_code:
            raise ValueError("کد تخفیف نامعتبر است")
        await replace_rule_with_code(session, int(order.id), discount)
        order.discount_amount = discount
        order.discount_code = used_code
        order.amount = max(0, base - discount)
        await session.flush()
        await record_code_discount(session, order, amount=discount)
    await session.commit()
    await session.refresh(order)
    return order


async def _reserve_discount_code(
    session: AsyncSession, code: str | None, amount: int, *, order: Order | None = None
) -> tuple[int, str | None]:
    """Atomically reserve one use at order creation (prevents max_uses races)."""
    if not code:
        return 0, None
    from sqlalchemy import or_

    normalized = "".join(code.split()).upper()
    gift = (await session.execute(select(ChargeCode).where(ChargeCode.code == normalized))).scalar_one_or_none()
    if gift:
        from app.services.gift_codes import reserve_gift_discount

        if order is None:
            return 0, None
        return await reserve_gift_discount(session, gift, order, amount)
    if _legacy_code_shop(order) is not None:
        return 0, None
    result = await session.execute(
        select(DiscountCode).where(DiscountCode.code == normalized, DiscountCode.is_active.is_(True))
    )
    row = result.scalar_one_or_none()
    if not row:
        return 0, None
    if row.max_uses is not None and row.used_count >= row.max_uses:
        return 0, None
    claim = await session.execute(
        update(DiscountCode)
        .where(
            DiscountCode.id == row.id,
            DiscountCode.is_active.is_(True),
            or_(
                DiscountCode.max_uses.is_(None),
                DiscountCode.used_count < DiscountCode.max_uses,
            ),
        )
        .values(used_count=DiscountCode.used_count + 1)
        .execution_options(synchronize_session=False)
    )
    if claim.rowcount != 1:
        return 0, None
    pct = max(0, min(100, int(row.percent or 0)))
    discount = int(amount * pct / 100)
    return discount, row.code


async def _apply_new_order_discount(
    session: AsyncSession, order: Order, code: str | None, *, automatic: bool = True,
) -> None:
    """Freeze one checkout reduction before any payment can be created."""
    try:
        if code and await apply_random_discount(session, order, code=code):
            return
        discount, used_code = await _reserve_discount_code(session, code, int(order.amount), order=order)
        order.amount = max(0, int(order.amount) - discount)
        order.discount_amount = int(order.discount_amount or 0) + discount
        order.discount_code = used_code
        await record_code_discount(session, order, amount=discount)
        await apply_automatic_discounts(session, order, random=automatic)
    except ValueError:
        await session.rollback()
        raise


async def create_order(
    session: AsyncSession,
    *,
    user_id: int,
    plan_id: int,
    reseller_id: int | None = None,
    discount_code: str | None = None,
    trial_phone_hash: str | None = None,
    trial_telegram_id: int | None = None,
    expected_price: int | None = None,
    apply_automatic_discount: bool = True,
    request_key: str | None = None,
) -> Order:
    """``request_key`` belongs to one purchase; ``purchase_requests`` answers its repeats."""
    plan = await get_catalog_plan(session, plan_id)
    if not plan or not plan.is_active:
        raise ValueError("پلن یافت نشد")
    assert_expected_price(displayed_quote(plan), expected_price)
    shop_rid = _shop_reseller_id()
    # Ignore sticky attribution from caller — shop bot context wins.
    _ = reseller_id
    if not plan.is_trial:
        await require_purchase_contact(session, user_id)
    if plan.is_trial:
        # One free trial per user per shop — unique claim closes the race window.
        shop_key = str(int(shop_rid)) if shop_rid is not None else "platform"
        if shop_rid is None and plan.owner_reseller_id is not None:
            raise ValueError("پلن تست این فروشگاه در دسترس نیست")
        from app.services.users import get_all_settings, on

        ui = await get_all_settings(session, reseller_id=shop_rid)
        phone_hash = (trial_phone_hash or "").strip() or None
        tg_id = int(trial_telegram_id) if trial_telegram_id else None
        if on(ui.get("trial_require_contact")) and not phone_hash:
            raise ValueError("برای دریافت تست باید شماره تماس خود را تأیید کنید")
        if on(ui.get("trial_require_iran_phone")) and not phone_hash:
            raise ValueError("برای دریافت تست باید شماره موبایل ایران را تأیید کنید")
        # Before the claim: a refused young account must not burn its one trial.
        await assert_trial_account_age(session, user_id, settings=ui)
        claim = TrialClaim(
            user_id=user_id,
            shop_key=shop_key,
            phone_hash=phone_hash,
            telegram_id=tg_id,
        )
        try:
            async with session.begin_nested():
                session.add(claim)
                await session.flush()
        except IntegrityError as exc:
            raise ValueError("پلن تست رایگان را قبلاً دریافت کرده‌اید") from exc
    await assert_plan_deliverable(session, shop_rid, plan)
    order = Order(
        user_id=user_id,
        plan_id=plan.id,
        reseller_id=shop_rid,
        amount=sale_price(plan),
        discount_amount=0,
        status=OrderStatus.PENDING.value,
        purchase_request_key=request_key,
    )
    session.add(order)
    await session.flush()
    await ensure_member(session, user_id, shop_rid)
    await _apply_new_order_discount(session, order, discount_code, automatic=apply_automatic_discount)
    if plan.is_trial:
        shop_key = str(int(shop_rid)) if shop_rid is not None else "platform"
        row = (
            await session.execute(
                select(TrialClaim).where(
                    TrialClaim.user_id == user_id,
                    TrialClaim.shop_key == shop_key,
                )
            )
        ).scalar_one_or_none()
        if row is not None:
            row.order_id = order.id
    await session.commit()
    await session.refresh(order)
    return order


def calc_custom_plan_price(
    *,
    gb: float | int,
    days: int,
    price_per_gb: int,
    price_per_day: int,
) -> int:
    # Ceil fractional GB so e.g. 1.9 is billed as 2 (never undercharge).
    gb_units = max(0, math.ceil(float(gb))) if float(gb) > 0 else 0
    return max(0, gb_units * int(price_per_gb) + int(days) * int(price_per_day))


CUSTOM_ORDER_NOTE = "custom"
CUSTOM_PLAN_UNPRICED = "قیمت پلن دلخواه هنوز تنظیم نشده است"


def _assert_shop_custom_plan_open(ui: dict) -> None:
    """The shop-wide custom plan is switched on; a shop may sell it without any fixed plan."""
    from app.services.users import on

    if not on(ui.get("custom_plan_enabled")):
        raise ValueError("پلن دلخواه فعال نیست")


def _checked_custom_size(terms: CustomTerms, data_limit_gb: float, duration_days: int) -> tuple[float, int]:
    gb = float(data_limit_gb)
    days = int(duration_days)
    if not math.isfinite(gb) or gb < terms.min_gb or gb > terms.max_gb:
        raise ValueError(f"حجم باید بین {terms.min_gb} تا {terms.max_gb} گیگابایت باشد")
    if days < terms.min_days or days > terms.max_days:
        raise ValueError(f"مدت باید بین {terms.min_days} تا {terms.max_days} روز باشد")
    return gb, days


def _assert_custom_link(link: CustomLink, shop_rid: int | None) -> None:
    """Delivery needs a template or groups; refuse before payment, not after it."""
    if shop_rid and not link.is_set:
        raise ValueError("برای پلن دلخواه، قالب یا گروه پاسارگارد اختصاصی فروشگاه را در تنظیمات مشخص کنید")
    if not link.template_id and not parse_group_ids(link.group_ids):
        raise ValueError(CUSTOM_PLAN_UNCONFIGURED)


async def _custom_naming(session: AsyncSession, ui: dict, shop_rid: int | None) -> tuple[str | None, ...]:
    """(prefix, suffix, pattern) of custom usernames; a shop uses only the values it saved."""
    keys = ("custom_plan_username_prefix", "custom_plan_username_suffix", "custom_plan_username_pattern")
    values = ui
    if shop_rid:
        from app.db.models import ResellerSetting

        own = await session.scalars(
            select(ResellerSetting).where(
                ResellerSetting.reseller_user_id == int(shop_rid), ResellerSetting.key.in_(keys)
            )
        )
        values = {row.key: row.value for row in own.all()}
    return tuple((str(values.get(key) or "").strip() or None) for key in keys)


async def create_custom_order(
    session: AsyncSession,
    *,
    user_id: int,
    data_limit_gb: float,
    duration_days: int,
    reseller_id: int | None = None,
    discount_code: str | None = None,
    category_id: int | None = None,
) -> Order:
    """Create an order for a user-chosen GB/days combo via an inactive temp Plan.

    With ``category_id`` the category's custom-plan terms apply and the service belongs to that
    category, so its renewals and add-on packs follow the category.
    """
    await require_purchase_contact(session, user_id)
    from app.services.users import get_all_settings

    shop_rid = _shop_reseller_id()
    _ = reseller_id  # sticky user attribution must not override shop context
    ui = await get_all_settings(session)
    scope = await custom_scope(session, ui, category_id=category_id, shop_id=shop_rid)
    if scope.category_id is None:
        _assert_shop_custom_plan_open(ui)
    terms = custom_terms(scope.ui)
    gb, days = _checked_custom_size(terms, data_limit_gb, duration_days)
    amount = calc_custom_plan_price(
        gb=gb, days=days, price_per_gb=terms.price_per_gb, price_per_day=terms.price_per_day,
    )
    if amount <= 0:
        # Both rates left at 0: anyone could take any size for free, any number of times.
        raise ValueError(CUSTOM_PLAN_UNPRICED)
    link = await custom_link(session, scope, shop_id=shop_rid)
    _assert_custom_link(link, shop_rid)
    name_prefix, name_suffix, name_pattern = await _custom_naming(session, ui, shop_rid)
    plan = Plan(
        name="پلن دلخواه",
        description=f"سفارشی {gb:g} گیگابایت / {days} روز",
        price=amount,
        duration_days=days,
        data_limit_gb=gb,
        pg_template_id=link.template_id,
        pg_group_ids=link.group_ids,
        pg_username_prefix=name_prefix,
        pg_username_suffix=name_suffix,
        pg_username_pattern=name_pattern,
        owner_reseller_id=shop_rid,
        category_id=scope.category_id,
        is_active=False,
        is_trial=False,
        sort_order=9999,
    )
    # The buyer picks the size, so a size the role refuses is explained instead of «not available».
    await assert_plan_deliverable(session, shop_rid, plan, explain_bounds=True)
    session.add(plan)
    await session.flush()

    amount = quote_price(PriceTarget(amount, kind="custom"), await active_discounts(session, shop_id=shop_rid)).price
    order = Order(
        user_id=user_id,
        plan_id=plan.id,
        reseller_id=shop_rid,
        amount=amount,
        discount_amount=0,
        status=OrderStatus.PENDING.value,
        note=CUSTOM_ORDER_NOTE,
    )
    session.add(order)
    await session.flush()
    await ensure_member(session, user_id, shop_rid)
    await _apply_new_order_discount(session, order, discount_code)
    await session.commit()
    await session.refresh(order)
    return order


def parse_wholesale_tiers(raw: str | None) -> list[dict]:
    """Parse wholesale discount tiers from settings JSON.

    Expected shape: [{"min":5,"percent":10},{"min":20,"percent":20}]
    Invalid entries are skipped. Sorted by min ascending.
    """
    import json

    text = (raw or "").strip()
    if not text:
        return []
    try:
        data = json.loads(text)
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    tiers: list[dict] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        try:
            mn = int(item.get("min"))
            pct = int(item.get("percent"))
        except (TypeError, ValueError):
            continue
        if mn < 1 or pct < 0 or pct > 100:
            continue
        tiers.append({"min": mn, "percent": pct})
    tiers.sort(key=lambda t: t["min"])
    return tiers


def wholesale_bounds(ui: dict | None) -> tuple[int, int]:
    ui = ui or {}
    try:
        mn = int(float(ui.get("wholesale_min_qty") or 5))
    except (TypeError, ValueError):
        mn = 5
    try:
        mx = int(float(ui.get("wholesale_max_qty") or 20))
    except (TypeError, ValueError):
        mx = 20
    mn = max(1, mn)
    mx = max(mn, mx)
    return mn, mx


def wholesale_tier_percent(qty: int, tiers: list[dict]) -> int:
    best = 0
    for t in tiers:
        if int(qty) >= int(t["min"]):
            best = int(t["percent"])
    return best


def calc_wholesale_price(*, unit_price: int, quantity: int, percent: int) -> tuple[int, int]:
    """Return (payable_amount, discount_amount) for wholesale qty."""
    gross = max(0, int(unit_price)) * max(1, int(quantity))
    pct = max(0, min(100, int(percent)))
    discount = int(gross * pct / 100)
    return max(0, gross - discount), discount


def wholesale_description(ui: dict | None) -> str:
    """Persian help text shown in the bot wholesale flow."""
    ui = ui or {}
    mn, mx = wholesale_bounds(ui)
    tiers = parse_wholesale_tiers(ui.get("wholesale_tiers"))
    lines = [
        f"حداقل خرید: <b>{mn}</b> عدد",
        f"حداکثر خرید: <b>{mx}</b> عدد",
    ]
    if tiers:
        lines.append("")
        lines.append("تخفیف پلکانی:")
        for t in tiers:
            lines.append(
                f"• خرید از <b>{t['min']}</b> عدد به بالا → <b>{t['percent']}٪</b> تخفیف"
            )
    else:
        lines.append("")
        lines.append("در حال حاضر تخفیف پلکانی تعریف نشده است.")
    return "\n".join(lines)


def plan_limit_bytes(plan: Plan) -> int:
    """Per-user limit of a non-template plan in bytes; 0 is unlimited (same rounding as delivery)."""
    return int(plan.data_limit_gb * (1024**3)) if plan.data_limit_gb is not None else 0


async def _assert_plan_volume_available(
    session: AsyncSession, shop_rid: int | None, plan: Plan, *, quantity: int = 1
) -> None:
    """Refuse an order the shop cannot deliver within its volume ceiling; delivery holds it again.

    A template plan's volume lives in the panel and is read at delivery, so only the shop itself is checked.
    """
    if shop_rid is None:
        return
    per_user = plan_limit_bytes(plan)
    try:
        if plan.pg_template_id:
            return await assert_shop_may_sell(session, int(shop_rid), "customer")
        await assert_volume_delta_allowed(
            session, shop_id=int(shop_rid), delta_bytes=per_user * max(1, int(quantity)), audience="customer",
        )
    except VolumeAllocationError as e:
        raise ValueError(e.user_message()) from e


async def _assert_shop_can_afford_plan(
    session: AsyncSession, shop_rid: int | None, plan: Plan, *, quantity: int = 1
) -> None:
    """Refuse an order its PAYG shop cannot pay for, before the buyer pays.

    A template plan's volume lives in the panel, so its price is only known at delivery,
    which still charges atomically and refuses safely.
    """
    if shop_rid is None or not await shop_charges_at_creation(session, int(shop_rid)):
        return
    if plan.pg_template_id:
        return
    change = ServiceChange(
        ChargeEvent.CREATE, data_limit_bytes=plan_limit_bytes(plan), days=int(plan.duration_days or 0)
    )
    await _assert_affordable(session, shop_rid, change, quantity=quantity)


async def _assert_plan_provision(session: AsyncSession, shop_id: int, plan: Plan, *, quantity: int = 1) -> None:
    """The panel-role gate of a delivery: the shop's admin may create these users now."""
    pg_owner, pg_role_id = await _reseller_pg_link(session, shop_id)
    await assert_provision_create(
        session,
        reseller_user_id=shop_id,
        pg_admin_username=pg_owner,
        pg_role_id=pg_role_id,
        data_limit=int(plan.data_limit_gb * 1024**3) if plan.data_limit_gb is not None else None,
        expire_ts=int(time.time()) + plan.duration_days * 86400 if plan.duration_days else None,
        hwid_limit=plan_hwid_value(plan),
        from_template=bool(plan.pg_template_id),
        template_id=plan.pg_template_id or None,
        on_hold_timeout=delivery_wait_seconds(plan),
        quantity=quantity,
    )


async def _assert_shop_writable(session: AsyncSession, shop_id: int) -> None:
    """The panel gate every change of an existing user passes: the shop's admin is neither limited nor disabled."""
    pg_owner, pg_role_id = await _reseller_pg_link(session, shop_id)
    await assert_provision_renew(
        session, reseller_user_id=shop_id, pg_admin_username=pg_owner, pg_role_id=pg_role_id, from_template=True,
    )


async def _assert_sale_open(
    session: AsyncSession, shop_id: int, gate: Awaitable[None], *, explain_bounds: bool = False
) -> None:
    """Refuse a sale whose delivery the panel would refuse now, in words meant for the buyer.

    A silent panel says nothing about the shop, so it stops no sale: the delivery checks again and is
    retried once the panel answers.
    """
    try:
        with web_read_budget(seconds=SALE_CHECK_SECONDS):
            await gate
    except ProvisionUnreadable:
        logger.warning("sale check skipped shop=%s: the panel did not answer", shop_id, exc_info=True)
    except ProvisionError as exc:
        logger.warning("sale refused shop=%s: %s", shop_id, exc.message)
        if explain_bounds and isinstance(exc, ProvisionBoundError):
            raise ValueError(exc.message) from exc
        if exc.refusal is not None:
            await note_refused_sale(session, shop_id, exc.refusal)
        raise ValueError(CUSTOMER_UNAVAILABLE_MSG) from exc


async def assert_plan_deliverable(
    session: AsyncSession, shop_rid: int | None, plan: Plan, *, quantity: int = 1, explain_bounds: bool = False
) -> None:
    """Refuse a new service of ``plan`` the shop cannot deliver now.

    Checks its volume ceiling, its PAYG balance and its panel admin (limited, disabled, user cap, role bounds).
    """
    if shop_rid is None:
        return
    await _assert_plan_volume_available(session, shop_rid, plan, quantity=quantity)
    await _assert_shop_can_afford_plan(session, shop_rid, plan, quantity=quantity)
    gate = _assert_plan_provision(session, int(shop_rid), plan, quantity=quantity)
    await _assert_sale_open(session, int(shop_rid), gate, explain_bounds=explain_bounds)


async def assert_service_change_open(session: AsyncSession, shop_rid: int | None) -> None:
    """Refuse a renewal or a pack while the shop's panel admin may not change its users."""
    if shop_rid is not None:
        await _assert_sale_open(session, int(shop_rid), _assert_shop_writable(session, int(shop_rid)))


def _planned_period(info: dict, terms: dict) -> dict:
    """The panel target of an order's frozen terms: a new period, or a change of the running one."""
    from app.services.service_renewals import calculate_renewal  # imports this module

    return change_result(info, terms) if is_in_period(terms) else calculate_renewal(info, terms)


async def _assert_renewal_volume_available(
    session: AsyncSession, shop_id: int, service: UserService, terms: dict
) -> None:
    """Refuse a renewal that would give more volume than the shop has left; the write holds it again."""
    from app.services.pasarguard import get_pg_for_reseller

    if not service.pg_user_id or not await shop_is_gated(session, shop_id):
        return
    try:
        with web_read_budget(seconds=SALE_CHECK_SECONDS):
            pg = for_service(await get_pg_for_reseller(session, shop_id), service)
            info = await pg.get_user_by_id(int(service.pg_user_id))
    except (PasarGuardError, httpx.HTTPError, TimeoutError):
        logger.warning("renewal volume check skipped service=%s", service.id, exc_info=True)
        return
    limit = int(_planned_period(info, terms)["payload"]["data_limit"])
    gain = volume_now(info).gain(new_limit=limit) if limit else 0
    if limit and gain <= 0:
        return
    try:
        await assert_volume_delta_allowed(session, shop_id=shop_id, delta_bytes=gain, audience="customer")
    except VolumeAllocationError as exc:
        raise ValueError(exc.user_message()) from exc


async def assert_order_deliverable(session: AsyncSession, order: Order) -> None:
    """Checked again right before money is taken: the shop may have filled up since the order was made."""
    note = _order_note(order)
    if note.startswith("res_pkg:"):
        from app.services.reseller_package_orders import assert_package_order_open  # imports this module

        await assert_package_order_open(session, order)
    if is_plan_change(note):
        from app.services.service_plan_change import assert_change_payable  # imports this module

        await assert_change_payable(session, order)
    if not order.reseller_id:
        return
    shop_id = int(order.reseller_id)
    if note.startswith("reseller_app:"):
        from app.services.child_applications import assert_payable  # imports this module

        await assert_payable(session, order)
        return
    if is_addon_order_note(note):
        from app.services.service_addons import assert_pack_order_available  # imports this module

        await assert_service_change_open(session, shop_id)
        await assert_pack_order_available(session, order)
        return
    if note.startswith("renew:"):
        await assert_service_change_open(session, shop_id)
        service = await session.get(UserService, order.service_id) if order.service_id else None
        terms = json.loads(order.renewal_snapshot) if order.renewal_snapshot else None
        if service is not None and terms and not terms.get("target"):
            await _assert_renewal_volume_available(session, shop_id, service, terms)
        return
    plan = await session.get(Plan, order.plan_id) if order.plan_id else None
    if plan is not None and not is_mutation_order_note(note):
        await assert_plan_deliverable(session, shop_id, plan, quantity=order_quantity(order))


async def _assert_affordable(
    session: AsyncSession, shop_rid: int, change: ServiceChange, *, quantity: int = 1
) -> None:
    try:
        await assert_shop_can_afford(session, int(shop_rid), change, quantity=quantity)
    except ProvisionError as e:
        logger.warning("payg checkout refused shop=%s: %s", shop_rid, e.message)
        raise ValueError(SHORTFALL_FOR_CUSTOMER) from e


async def _hold_delivery_volume(
    session: AsyncSession, order: Order, plan: Plan, pg, *, data_limit: int | None, quantity: int
) -> HeldVolume | None:
    """Hold the volume of a shop delivery before its panel calls; None for the platform."""
    try:
        return await hold_plan_create(
            session, shop_id=order.reseller_id, pg=pg, template_id=plan.pg_template_id,
            data_limit=data_limit, quantity=quantity, key=f"order:{int(order.id)}", audience="customer",
        )
    except ProvisionError as e:
        raise ValueError(e.message) from e


async def _charge_delivery(
    session: AsyncSession, order: Order, plan: Plan, pg, *, data_limit: int | None, quantity: int
) -> ResellerCharge | None:
    """Take the shop's PAYG charge for a delivery before its panel calls; None when nothing is due."""
    if not order.reseller_id or not await shop_charges_at_creation(session, int(order.reseller_id)):
        return None
    limit, days = int(data_limit or 0), int(plan.duration_days or 0)
    try:
        if plan.pg_template_id and _order_note(order) != CUSTOM_ORDER_NOTE:
            limit, days = await read_template_volume(pg, int(plan.pg_template_id))
        return await charge_shop_change(
            session,
            shop_id=int(order.reseller_id),
            change=ServiceChange(ChargeEvent.CREATE, data_limit_bytes=limit, days=days),
            request_key=f"order:{int(order.id)}",
            pg_username=f"order:{int(order.id)}",
            panel_target={"order_id": int(order.id), "plan_id": int(plan.id), "quantity": quantity},
            quantity=quantity,
            created_by="delivery",
        )
    except ProvisionError as e:
        # The reseller's wallet or package detail stays with the shop staff, not the buyer.
        logger.warning("payg delivery charge refused order=%s: %s", order.id, e.message)
        raise ValueError(SHORTFALL_FOR_CUSTOMER) from e


async def _hold_and_charge_delivery(
    session: AsyncSession, order: Order, plan: Plan, pg, *, data_limit: int | None, quantity: int
) -> tuple[HeldVolume | None, ResellerCharge | None]:
    """Hold the delivery's volume, then take its PAYG charge; a refused charge frees the hold."""
    hold = await _hold_delivery_volume(session, order, plan, pg, data_limit=data_limit, quantity=quantity)
    try:
        charge = await _charge_delivery(session, order, plan, pg, data_limit=data_limit, quantity=quantity)
    except ValueError as exc:
        await settle_failed_hold(session, hold, exc, panel_touched=False)
        raise
    return hold, charge


def order_quantity(order: Order) -> int:
    qty = getattr(order, "quantity", None)
    n: int | None
    try:
        n = int(qty) if qty is not None else None
    except (TypeError, ValueError):
        n = None
    if n is None or n < 1:
        note = (order.note or "").strip()
        if note.startswith("wholesale:"):
            try:
                n = int(note.split(":", 1)[1])
            except (TypeError, ValueError):
                n = 1
        else:
            n = 1
    return max(1, n)


async def create_wholesale_order(
    session: AsyncSession,
    *,
    user_id: int,
    plan_id: int,
    quantity: int,
    reseller_id: int | None = None,
) -> Order:
    """Create a bulk order for N identical services of one catalog plan."""
    await require_purchase_contact(session, user_id)
    from app.services.users import get_all_settings, on

    ui = await get_all_settings(session)
    if not on(ui.get("wholesale_enabled")):
        raise ValueError("فروش عمده فعال نیست")
    plan = await get_catalog_plan(session, plan_id)
    if not plan or not plan.is_active or plan.is_trial:
        raise ValueError("پلن برای فروش عمده در دسترس نیست")
    # The plan's category may have its own quantity range and discount tiers.
    ui = await category_wholesale_ui(session, ui, category_id=plan.category_id)

    mn, mx = wholesale_bounds(ui)
    qty = int(quantity)
    if qty < mn or qty > mx:
        raise ValueError(f"تعداد باید بین {mn} تا {mx} باشد")

    tiers = parse_wholesale_tiers(ui.get("wholesale_tiers"))
    pct = wholesale_tier_percent(qty, tiers)
    amount, discount = calc_wholesale_price(
        unit_price=sale_price(plan), quantity=qty, percent=pct
    )
    shop_rid = _shop_reseller_id()
    _ = reseller_id
    await assert_plan_deliverable(session, shop_rid, plan, quantity=qty)
    order = Order(
        user_id=user_id,
        plan_id=plan.id,
        reseller_id=shop_rid,
        amount=amount,
        discount_amount=discount,
        discount_code=f"wholesale:{pct}%" if pct else None,
        quantity=qty,
        status=OrderStatus.PENDING.value,
        note=f"wholesale:{qty}",
    )
    session.add(order)
    await ensure_member(session, user_id, shop_rid)
    await session.flush()
    await record_code_discount(session, order, amount=discount)
    await apply_random_discount(session, order)
    await session.commit()
    await session.refresh(order)
    return order


_PAYABLE_ORDER_STATUSES = frozenset(
    {
        OrderStatus.PENDING.value,
        OrderStatus.REJECTED.value,
        OrderStatus.AWAITING_RECEIPT.value,
    }
)


class OrderAlreadyClaimed(ValueError):
    """Another request took the order between reading and claiming it."""


async def _claim_payable_order(
    session: AsyncSession,
    order: Order,
    *,
    payment_method: str,
    statuses: Iterable[str] = _PAYABLE_ORDER_STATUSES,
) -> Order:
    """Atomically claim an order in one of ``statuses`` → PAID. Prevents double wallet/free pay."""
    if order.status == OrderStatus.DELIVERED.value:
        return order
    order_id = int(order.id)
    with session.no_autoflush:
        claim = await session.execute(
            update(Order)
            .where(
                Order.id == order_id,
                Order.status.in_(tuple(statuses)),
            )
            .values(status=OrderStatus.PAID.value, payment_method=payment_method)
            .execution_options(synchronize_session=False)
        )
    if claim.rowcount != 1:
        fresh = await session.get(Order, order_id)
        if fresh and fresh.status == OrderStatus.DELIVERED.value:
            return fresh
        raise OrderAlreadyClaimed("این سفارش قابل پرداخت نیست")
    await session.refresh(order)
    return order


async def claim_order_awaiting_approval(session: AsyncSession, order: Order) -> Order:
    """Staff approval of an order that waits without an open receipt; refused once its status changed."""
    result = await session.execute(
        update(Order)
        .where(Order.id == int(order.id), Order.status == OrderStatus.AWAITING_APPROVAL.value)
        .values(status=OrderStatus.PAID.value)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        await session.refresh(order)
        raise ValueError("این سفارش قابل تأیید نیست")
    await session.commit()
    await session.refresh(order)
    return order


MANUAL_APPROVAL_ACTOR = "تأیید دستی سفارش بدون رسید"


async def manual_fulfill_unpaid_order(
    session: AsyncSession,
    order: Order,
    *,
    note: str = "web manual approve",
    attempt: DeliveryAttempt | None = None,
) -> tuple[Order, Payment]:
    """Staff override: mark an unpaid order paid and deliver without a receipt.

    Used when status is pending / awaiting_receipt (no pending payment row).
    Still respects single-delivery guards (service_id / delivered).
    """
    note_txt = _order_note(order)
    is_mutation = is_mutation_order_note(note_txt)
    if order.status == OrderStatus.DELIVERED.value:
        raise ValueError("این سفارش قبلاً تحویل شده")
    if order.service_id and not is_mutation:
        raise ValueError("این سفارش قبلاً تحویل شده")
    if order.status not in _PAYABLE_ORDER_STATUSES:
        raise ValueError("این سفارش قابل تأیید نیست")

    method = (order.payment_method or PaymentMethod.CARD.value).strip() or PaymentMethod.CARD.value
    # Only from the status staff saw: an order somebody rejected meanwhile is not delivered.
    order = await _claim_payable_order(session, order, payment_method=method, statuses=(order.status,))
    if order.status == OrderStatus.DELIVERED.value:
        # Concurrent path already finished
        pay = (
            await session.execute(
                select(Payment)
                .where(Payment.order_id == order.id)
                .order_by(Payment.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if pay is None:
            raise ValueError("این سفارش قبلاً تحویل شده")
        return order, pay

    payment = Payment(
        order_id=order.id,
        user_id=order.user_id,
        amount=order.amount,
        method=method,
        status=PaymentStatus.APPROVED.value,
        review_note=(note or "").strip() or "web manual approve",
    )
    session.add(payment)
    await session.flush()
    await count_deposit(session, payment, actor=MANUAL_APPROVAL_ACTOR)
    await session.commit()
    await session.refresh(order)
    await session.refresh(payment)

    return await fulfill_paid_order(session, order, attempt=attempt), payment


def wallet_purchase_reason(order: Order) -> str:
    """Human-readable wallet debit reason (shows wholesale clearly in تراکنش‌ها)."""
    qty = order_quantity(order)
    note = (order.note or "").strip()
    if note.startswith("wholesale:") or qty > 1:
        return f"خرید عمده #{order.id} ({qty} سرویس)"
    if note.startswith("renew:"):
        return f"{renewal_label(note, renewal='تمدید سرویس')} #{order.id}"
    if note.startswith("svc_addon:"):
        return f"افزونه سرویس #{order.id}"
    if note.startswith("reseller_app:"):
        return f"هزینه {'پنل فروش' if order.reseller_id else 'نمایندگی'} #{order.id}"
    if note.startswith("res_cap:"):
        return f"ظرفیت نمایندگی #{order.id}"
    if note.startswith("res_pkg:"):
        return f"تمدید پلن نمایندگی #{order.id}"
    return f"خرید سفارش #{order.id}"


async def _resume_paid_wallet_order(
    session: AsyncSession, order: Order, user, *, attempt: DeliveryAttempt | None = None
) -> Order:
    """Continue delivery for an already-PAID wallet order (crash recovery)."""
    _ = user
    return await fulfill_paid_order(session, order, attempt=attempt)


async def _require_checkout_contact(session: AsyncSession, order: Order) -> None:
    if is_mutation_order_note(order.note) or order.plan_id is None:
        return
    if not await purchase_contact_needed(session, order.user_id, shop_key=order.reseller_id or 0):
        return
    is_trial = await session.scalar(select(Plan.is_trial).where(Plan.id == order.plan_id))
    if not is_trial:
        raise ValueError(CONTACT_REQUIRED_MESSAGE)


async def _resume_unfinished_wallet_order(session: AsyncSession, order: Order, user) -> Order | None:
    """Crash recovery: PAID wallet order with an approved payment whose delivery never finished.

    Returns None when the order is not in that state. Refuses to deliver again when an
    earlier attempt left the panel outcome unknown; staff decide that case.
    """
    if not (
        order.status == OrderStatus.PAID.value
        and (order.payment_method or "") == PaymentMethod.WALLET.value
    ):
        return None
    existing = (
        await session.execute(
            select(Payment)
            .where(
                Payment.order_id == order.id,
                Payment.method == PaymentMethod.WALLET.value,
                Payment.status == PaymentStatus.APPROVED.value,
            )
            .order_by(Payment.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing is None:
        return None
    if existing.review_note == UNKNOWN_DELIVERY_NOTE:
        # The panel may already hold this buyer's account; staff decide, not a re-tap.
        raise DeliveryOutcomeUnknown()
    from app.services.service_renewals import RenewalPendingReview  # local: it imports this module

    attempt = DeliveryAttempt()
    try:
        resumed = await _resume_paid_wallet_order(session, order, user, attempt=attempt)
    except Exception as exc:
        await _reload_after_failed_checkout(session, exc, order, user)
        if attempt.panel_may_hold_account:
            unknown = await hold_unknown_delivery_for_review(session, order, error=str(exc))
            if isinstance(exc, RenewalPendingReview):
                raise
            raise unknown from exc
        await _list_paid_undelivered_order(session, order, existing, exc)
        raise
    if resumed.status == OrderStatus.DELIVERED.value:
        # Local import: delivery_failures imports this module.
        from app.services.delivery_failures import resolve_delivery_failure

        await resolve_delivery_failure(session, int(resumed.id))
        await session.commit()
    return resumed


async def _list_paid_undelivered_order(
    session: AsyncSession, order: Order, payment: Payment | None, exc: Exception
) -> None:
    """List an order that kept its money but has no delivery, for the retry job and staff.

    Nothing is listed while another request still delivers the order or already settled it.
    """
    await session.refresh(order)
    if order.status != OrderStatus.PAID.value:
        return
    # Local import: delivery_failures imports this module.
    from app.services.delivery_failures import note_delivery_send_failure

    await note_delivery_send_failure(session, order=order, payment=payment, error=str(exc))


@outside_web_read_budget
async def pay_with_wallet(session: AsyncSession, order: Order, user) -> Order:
    if order.status == OrderStatus.DELIVERED.value:
        return order
    # Fail-closed: never debit one user for another user's order
    try:
        oid_user = int(order.user_id)
        payer = int(getattr(user, "id", 0) or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError("سفارش متعلق به این کاربر نیست") from exc
    if payer <= 0 or oid_user != payer:
        raise ValueError("سفارش متعلق به این کاربر نیست")

    resumed = await _resume_unfinished_wallet_order(session, order, user)
    if resumed is not None:
        return resumed

    if order.status not in _PAYABLE_ORDER_STATUSES:
        raise ValueError("این سفارش قابل پرداخت با کیف پول نیست")
    await _require_checkout_contact(session, order)
    if _delivers_to_panel_user(order) and await panel_is_silent(within=WALLET_PANEL_CHECK_SECONDS):
        raise ValueError(PANEL_SILENT_FOR_CUSTOMER)
    await assert_order_deliverable(session, order)

    payment: Payment | None = None
    debited = False
    committed = False
    attempt = DeliveryAttempt()
    order = await _claim_payable_order(
        session, order, payment_method=PaymentMethod.WALLET.value
    )
    if order.status == OrderStatus.DELIVERED.value:
        return order
    try:
        # Single DB transaction for claim + debit + payment row (commit=False debit).
        # Prevents: wallet drained / order PAID / no payment row after a mid-flow crash.
        shop_id = int(order.reseller_id) if order.reseller_id else None
        will_debit = order.amount > 0
        if will_debit:
            await debit_wallet(
                session,
                user,
                order.amount,
                wallet_purchase_reason(order),
                shop_id=shop_id,
                commit=False,
            )
        payment = Payment(
            order_id=order.id,
            user_id=user.id,
            amount=order.amount,
            method=PaymentMethod.WALLET.value,
            status=PaymentStatus.APPROVED.value,
            wallet_shop_id=shop_id,
        )
        session.add(payment)
        await close_unpaid_payments(session, int(order.id))
        await session.commit()
        committed = True
        debited = will_debit
        await session.refresh(order)
        await session.refresh(payment)
        return await _resume_paid_wallet_order(session, order, user, attempt=attempt)
    except Exception as exc:
        from app.services.service_renewals import RenewalPendingReview

        payment_id = getattr(payment, "id", None) if payment is not None else None
        payment_note = getattr(payment, "review_note", None) if payment_id is not None else None
        await _reload_after_failed_checkout(session, exc, order, user)
        if isinstance(exc, RenewalPendingReview):
            # A lost panel response is not evidence that the paid renewal failed: keep the
            # money, list the order for the retry job (it re-sends the saved target) and staff.
            await hold_unknown_delivery_for_review(session, order, error=str(exc))
            raise
        if attempt.panel_may_hold_account:
            # The panel may have created the account: refunding now would sell it for free.
            raise await hold_unknown_delivery_for_review(session, order, error=str(exc)) from exc
        if not committed:
            await _reopen_unpaid_wallet_checkout(session, order, exc)
            raise
        refunded = await _refund_failed_wallet_checkout(
            session, order, user, payment=payment, payment_id=payment_id, payment_note=payment_note,
            debited=debited,
        )
        if not refunded:
            await _list_paid_undelivered_order(session, order, payment, exc)
            raise ValueError(WALLET_CHECKOUT_BUSY) from exc
        if isinstance(exc, ShopCannotDeliver):
            logger.warning("wallet purchase refused by the shop's panel account order=%s: %s", order.id, exc)
            raise ValueError(CUSTOMER_UNAVAILABLE_MSG) from exc
        raise


async def _reload_after_failed_checkout(session: AsyncSession, exc: Exception, order: Order, user) -> None:
    """Make ``order`` and ``user`` readable again after the wallet checkout failed."""
    if isinstance(exc, SQLAlchemyError):
        # Only a database error leaves the session unusable. The rollback expires every loaded
        # row, so reload the two the failure path reads (the caller read the payment first).
        await rollback_quiet(session)
        await session.refresh(order)
        if user in session:
            await session.refresh(user)
    elif getattr(order, "renewal_snapshot", None):
        await session.refresh(order)
        await session.refresh(user)


async def _reopen_unpaid_wallet_checkout(session: AsyncSession, order: Order, exc: Exception) -> None:
    """Undo the order claim of a checkout that failed before the money was taken."""
    if isinstance(exc, SQLAlchemyError):
        # The rollback already undid the claim, and another request may hold the order now.
        return
    order.status = OrderStatus.PENDING.value
    await session.commit()


async def _refund_failed_wallet_checkout(
    session: AsyncSession,
    order: Order,
    user,
    *,
    payment: Payment | None,
    payment_id: int | None,
    payment_note: str | None,
    debited: bool,
) -> bool:
    """Reject the payment, credit the debit back and reopen the order, in one transaction.

    Both rows are claimed by status. A refund that already took the payment (staff, a concurrent
    call) is not credited a second time. False, with nothing changed, when another request delivers
    the order or has delivered it: its money must not go back then.
    """
    if not await reopen_undelivered_order(session, int(order.id), payment_id=payment_id):
        # Nothing was changed; end the transaction before the caller reads the order again.
        await session.commit()
        return False
    note = payment_note or WALLET_REFUND_NOTE
    claimed = payment_id is None or await _claim_payment_rejection(session, int(payment_id), note=note)
    if claimed and payment is not None:
        payment.status = PaymentStatus.REJECTED.value
        payment.review_note = note
    if claimed and debited and order.amount > 0:
        shop_id = int(order.reseller_id) if order.reseller_id else None
        await credit_wallet(
            session, user, order.amount, f"برگشت خرید ناموفق #{order.id}", shop_id=shop_id, commit=False,
        )
    order.status = OrderStatus.PENDING.value
    await session.commit()
    return True


async def mark_order_free_paid(session: AsyncSession, order: Order, user_id: int) -> Order:
    """Mark a zero-amount order as paid with an approved payment row."""
    if order.amount > 0:
        raise ValueError("فقط سفارش رایگان قابل علامت‌گذاری رایگان است")
    if order.status == OrderStatus.DELIVERED.value:
        return order
    await _require_checkout_contact(session, order)
    order = await _claim_payable_order(
        session, order, payment_method=PaymentMethod.WALLET.value
    )
    if order.status == OrderStatus.DELIVERED.value:
        return order
    session.add(
        Payment(
            order_id=order.id,
            user_id=user_id,
            amount=0,
            method=PaymentMethod.WALLET.value,
            status=PaymentStatus.APPROVED.value,
        )
    )
    await session.commit()
    await session.refresh(order)
    return order


def is_unsent_panel_request(exc: BaseException) -> bool:
    """True when the panel never received the request (no connection), so nothing was created."""
    return isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))


@dataclass(slots=True)
class DeliveryAttempt:
    """What a failed ``deliver_order`` may have left on the panel."""

    panel_may_hold_account: bool = False


UNKNOWN_DELIVERY_NOTE = "delivery_outcome_unknown"
WALLET_REFUND_NOTE = "delivery_failed_refunded"
WALLET_CHECKOUT_BUSY = (
    "این سفارش با یک درخواست دیگر در حال انجام است یا انجام شده؛ چند لحظه بعد «سرویس‌های من» را ببینید"
)


async def _claim_payment_rejection(session: AsyncSession, payment_id: int, *, note: str) -> bool:
    """Move an approved payment to rejected; False when another refund already took it."""
    result = await session.execute(
        update(Payment)
        .where(Payment.id == payment_id, Payment.status == PaymentStatus.APPROVED.value)
        .values(status=PaymentStatus.REJECTED.value, review_note=note)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


class DeliveryOutcomeUnknown(ValueError):
    """A paid delivery failed after the panel may have created the account."""

    def __init__(self) -> None:
        super().__init__(
            "پرداخت شما ثبت شد اما نتیجه تحویل سرویس نیاز به بررسی پشتیبانی دارد. "
            "دوباره خرید نکنید."
        )


async def hold_unknown_delivery_for_review(
    session: AsyncSession, order: Order, *, error: str
) -> DeliveryOutcomeUnknown:
    """Keep the paid order for staff after an unknown panel outcome; never refund or retry.

    The approved payment is stamped so automatic re-entry (a buyer tapping pay again)
    is refused, and the order is listed under failed deliveries for a staff decision.
    """
    payment = await session.scalar(
        select(Payment)
        .where(Payment.order_id == int(order.id), Payment.status == PaymentStatus.APPROVED.value)
        .order_by(Payment.id.desc())
        .limit(1)
    )
    # The stamp stops a second account. A renewal re-sends its saved absolute target instead,
    # so a retry (a buyer's re-tap or the retry job) stays allowed.
    if payment is not None and not _order_note(order).startswith("renew:"):
        payment.review_note = UNKNOWN_DELIVERY_NOTE
        await session.commit()
    # Local import: delivery_failures imports this module.
    from app.services.delivery_failures import note_delivery_send_failure

    await note_delivery_send_failure(session, order=order, payment=payment, error=error)
    return DeliveryOutcomeUnknown()


async def settle_failed_free_delivery(
    session: AsyncSession,
    order: Order,
    *,
    attempt: DeliveryAttempt,
    error: str,
    reopen: bool = True,
) -> Payment | None:
    """After a free order's delivery failed: revert it for a retry, or keep it for staff.

    When the panel may already hold the account (no answer to the create call), a retry
    would mint another one, so the order stays paid, its trial claim stays spent, and it is
    listed under failed deliveries. Returns its approved payment for the staff notice then;
    None when the order was reverted and the buyer may try again.
    """
    if not attempt.panel_may_hold_account:
        await revert_failed_free_delivery(session, order, reopen=reopen)
        return None
    payment = await session.scalar(
        select(Payment)
        .where(Payment.order_id == int(order.id), Payment.status == PaymentStatus.APPROVED.value)
        .order_by(Payment.id.desc())
        .limit(1)
    )
    # Local import: delivery_failures imports this module.
    from app.services.delivery_failures import note_delivery_send_failure

    await note_delivery_send_failure(session, order=order, payment=payment, error=error)
    return payment


async def revert_failed_free_delivery(
    session: AsyncSession, order: Order, *, reopen: bool = True
) -> None:
    """Undo a free claim after a delivery failure.

    ``reopen`` puts the order back to pending so the buyer can retry; otherwise it is
    cancelled (a staff free order keeps a zero amount and must not be paid later).
    """
    if getattr(order, "service_mutation_pending", False):
        return
    order.status = OrderStatus.PENDING.value if reopen else OrderStatus.CANCELLED.value
    pays = await session.execute(
        select(Payment).where(
            Payment.order_id == order.id,
            Payment.status == PaymentStatus.APPROVED.value,
        )
    )
    for p in pays.scalars().all():
        p.status = PaymentStatus.REJECTED.value
        p.review_note = p.review_note or "delivery_failed"
    # Release trial + reserved discount so a failed first attempt does not burn them
    await _release_trial_claim_for_order(session, order)
    await _release_order_discount(session, order)
    await session.commit()


async def _release_discount_code(session: AsyncSession, code: str | None, *, order: Order | None = None) -> None:
    """Best-effort decrement of a previously reserved discount use."""
    if order is not None and order.random_discount_id is not None:
        return
    if not code:
        return
    if order is not None:
        from app.services.gift_codes import release_gift_discount

        if await release_gift_discount(session, order):
            return
    normalized = code.upper().strip()
    if normalized.startswith("LOY"):
        # Loyalty path needs the order context — handled by release_loyalty_discount_for_order
        return
    await session.execute(
        update(DiscountCode)
        .where(
            DiscountCode.code == normalized,
            DiscountCode.used_count > 0,
        )
        .values(used_count=DiscountCode.used_count - 1)
        .execution_options(synchronize_session=False)
    )


async def _release_reserved_discount(session: AsyncSession, order: Order) -> None:
    """Give back the code or loyalty entitlement an unpaid order holds and release its ledger lines.

    The order's amounts are left alone; nothing is committed.
    """
    if order.discount_code:
        if str(order.discount_code).upper().startswith("LOY"):
            from app.services.loyalty import release_loyalty_discount_for_order

            await release_loyalty_discount_for_order(session, order)
        else:
            await _release_discount_code(session, order.discount_code, order=order)
    await release_rule_discount(session, int(order.id))
    await release_order_discounts(session, int(order.id))


async def _release_order_discount(session: AsyncSession, order: Order) -> None:
    """Undo the code reduction of an order that stays payable (a rejected or failed attempt).

    A random draw is kept: its amount is reserved for this order until the window ends.
    """
    if order.random_discount_id is not None:
        return
    if not order.discount_code:
        return
    await _release_reserved_discount(session, order)
    order.amount = int(order.amount) + int(order.discount_amount or 0)
    order.discount_amount = 0
    order.discount_code = None


def _trial_shop_key_for_order(order: Order) -> str:
    """Canonical TrialClaim.shop_key — must match create_order ('platform' / str(rid))."""
    return str(int(order.reseller_id)) if order.reseller_id is not None else "platform"


async def _release_trial_claim_for_order(session: AsyncSession, order: Order) -> None:
    """Drop unpaid trial claim so the user can retry after cancel/reject/stale cleanup."""
    claim = (
        await session.execute(
            select(TrialClaim).where(TrialClaim.order_id == int(order.id))
        )
    ).scalar_one_or_none()
    if claim is None:
        shop_key = _trial_shop_key_for_order(order)
        claim = (
            await session.execute(
                select(TrialClaim).where(
                    TrialClaim.user_id == order.user_id,
                    TrialClaim.shop_key == shop_key,
                )
            )
        ).scalar_one_or_none()
        # Only release unlinked or matching claims — never burn another order's claim.
        if claim is not None and claim.order_id is not None and int(claim.order_id) != int(order.id):
            return
    if claim is not None:
        await session.delete(claim)


FRESH_NEEDS_WALLET = "شروع دورهٔ تازه فقط با کیف پول پرداخت می‌شود؛ اول کیف پول را شارژ کنید."


async def start_card_payment(session: AsyncSession, order: Order, user_id: int) -> Payment:
    return await start_method_payment(session, order, user_id, PaymentMethod.CARD.value)


async def start_method_payment(
    session: AsyncSession,
    order: Order,
    user_id: int,
    method: str,
) -> Payment:
    """Atomically claim a payable order → AWAITING_RECEIPT (blocks wallet race)."""
    await _require_checkout_contact(session, order)
    await assert_method_open(session, int(order.reseller_id) if order.reseller_id else None, int(user_id), method)
    if change_way(order.note) == WAY_FRESH:
        # Its price counts what is left of the period today; a receipt may be approved days later.
        raise ValueError(FRESH_NEEDS_WALLET)
    await assert_order_deliverable(session, order)
    order_id = int(order.id)
    with session.no_autoflush:
        claim = await session.execute(
            update(Order)
            .where(
                Order.id == order_id,
                Order.status.in_(tuple(_PAYABLE_ORDER_STATUSES)),
            )
            .values(
                status=OrderStatus.AWAITING_RECEIPT.value,
                payment_method=method,
            )
            .execution_options(synchronize_session=False)
        )
    if claim.rowcount != 1:
        raise ValueError("این سفارش قابل پرداخت نیست")
    pending = list(
        (
            await session.execute(
                select(Payment).where(
                    Payment.order_id == order_id,
                    Payment.status == PaymentStatus.PENDING.value,
                )
            )
        ).scalars().all()
    )
    checkouts = await open_psp_checkouts(session, [int(p.id) for p in pending])
    if method == PaymentMethod.PSP.value:
        reused = reusable_psp_payment(
            pending, checkouts, amount=int(order.amount), now=datetime.now(timezone.utc)
        )
        if reused is not None:
            await session.commit()
            await session.refresh(reused)
            await session.refresh(order)
            return reused
    # Drop older pending payments when switching method, except gateway payments
    # whose link may still be paid; approve_payment supersedes them if another wins.
    for prev in pending:
        if int(prev.id) in checkouts:
            continue
        prev.status = PaymentStatus.REJECTED.value
        prev.review_note = prev.review_note or "replaced by new payment method"
    payment = Payment(
        order_id=order_id,
        user_id=user_id,
        amount=order.amount,
        method=method,
        status=PaymentStatus.PENDING.value,
    )
    session.add(payment)
    await session.commit()
    await session.refresh(payment)
    await session.refresh(order)
    return payment


def stars_amount_for_toman(amount_toman: int, toman_per_star: int) -> int:
    rate = max(1, int(toman_per_star or 1))
    return max(1, (int(amount_toman) + rate - 1) // rate)


async def release_unpaid_order_holds(session: AsyncSession, order: Order, *, reason: str) -> None:
    """Give back what an unpaid order held once it was claimed as cancelled; nothing is committed.

    The discount or loyalty code, the trial claim, an unsold custom plan and an unpaid agency
    application. Call it only after the caller's own atomic claim moved the order to cancelled,
    so two runs never release twice.
    """
    await _release_reserved_discount(session, order)
    # Always attempt trial release (create_order never sets note="trial:…").
    await _release_trial_claim_for_order(session, order)
    await discard_unsold_custom_plan(session, order)
    # Unblock reseller apply if this was an unpaid agency checkout.
    if (order.note or "").startswith("reseller_app:"):
        from app.services.resellers import cancel_application_for_order

        await cancel_application_for_order(session, order, reason=reason, commit=False)


async def release_rejected_order_holds(session: AsyncSession, order: Order) -> None:
    """Give back what a rejected order held; nothing is committed.

    A rejected order can still be paid again, so its custom plan stays until the order is cancelled or purged:
    without it the second payment could not be delivered.
    """
    await _release_order_discount(session, order)
    await _release_trial_claim_for_order(session, order)


async def attach_receipt(
    session: AsyncSession, payment: Payment, file_id: str, *, first_only: bool = False
) -> Payment:
    """Attach receipt only while payment is still pending (never overwrite approved/rejected).

    ``first_only`` refuses a payment that already has a receipt, so two concurrent
    uploads cannot both reach the reviewers.
    """
    payment_id = int(payment.id)
    conditions = [Payment.id == payment_id, Payment.status == PaymentStatus.PENDING.value]
    if first_only:
        conditions.append(Payment.receipt_file_id.is_(None))
    with session.no_autoflush:
        claim = await session.execute(
            update(Payment)
            .where(*conditions)
            .values(
                receipt_file_id=file_id,
                status=PaymentStatus.PENDING.value,
                receipt_at=datetime.now(timezone.utc),
            )
            .execution_options(synchronize_session=False)
        )
    if claim.rowcount != 1:
        raise ValueError("این پرداخت قابل بروزرسانی نیست")
    if payment.order_id:
        await session.execute(
            update(Order)
            .where(
                Order.id == payment.order_id,
                Order.status.in_(
                    [
                        OrderStatus.PENDING.value,
                        OrderStatus.AWAITING_RECEIPT.value,
                        OrderStatus.AWAITING_APPROVAL.value,
                    ]
                ),
            )
            .values(status=OrderStatus.AWAITING_APPROVAL.value)
            .execution_options(synchronize_session=False)
        )
    await session.commit()
    await session.refresh(payment)
    if payment.order_id:
        order = await session.get(Order, payment.order_id)
        if order is not None and not is_mutation_order_note(_order_note(order)):
            await record_order_funnel(session, order, STEP_RECEIPT, key=f"receipt:payment:{payment_id}")
    return payment


def _wallet_topup_credit_reason(payment_id: int) -> str:
    return f"شارژ کیف پول #{int(payment_id)}"


def _wallet_topup_idempotency_key(payment_id: int) -> str:
    """Ledger key that makes a second credit for the same top-up payment a no-op."""
    return f"topup:payment:{int(payment_id)}"


async def _wallet_topup_already_credited(
    session: AsyncSession, payment: Payment
) -> bool:
    """True when the idempotent top-up ledger row for this payment exists."""
    reason = _wallet_topup_credit_reason(int(payment.id))
    topup_shop = (
        int(payment.wallet_shop_id)
        if getattr(payment, "wallet_shop_id", None)
        else None
    )
    q = select(WalletTransaction.id).where(
        WalletTransaction.user_id == int(payment.user_id),
        WalletTransaction.reason == reason,
        WalletTransaction.amount == int(payment.amount),
    )
    if topup_shop is None:
        q = q.where(WalletTransaction.reseller_id.is_(None))
    else:
        q = q.where(WalletTransaction.reseller_id == topup_shop)
    row = (
        await session.execute(q.limit(1))
    ).scalar_one_or_none()
    return row is not None


async def _settle_topup_bonus(session: AsyncSession, payment_id: int) -> None:
    if await grant_after_topup(session, payment_id):
        await close_followup(session, FollowupKind.TOPUP, payment_id)


async def _resume_approved_payment(
    session: AsyncSession, payment: Payment, *, attempt: DeliveryAttempt | None = None
) -> Order | None:
    """Continue after APPROVED claim when credit/delivery never finished.

    Security invariants:
    - Never credit a wallet top-up twice (ledger reason check).
    - Never mint a second VPN user for an already-delivered order.
    - APPROVED + incomplete work is retriable; APPROVED + complete is terminal.
    """
    if payment.is_wallet_topup:
        topup_payment_id = int(payment.id)
        if await _wallet_topup_already_credited(session, payment):
            # A crash may have come between the credit and its bonus; granting is idempotent.
            await _settle_topup_bonus(session, topup_payment_id)
            return None
        user = await session.get(BotUser, payment.user_id)
        if not user:
            payment.status = PaymentStatus.PENDING.value
            payment.reviewed_by = None
            payment.review_note = (
                payment.review_note or "wallet topup blocked: bot user missing"
            )
            await session.commit()
            raise ValueError(
                "کاربر پرداخت‌کننده برای شارژ کیف پول یافت نشد — تأیید لغو شد"
            )
        try:
            topup_shop = (
                int(payment.wallet_shop_id)
                if getattr(payment, "wallet_shop_id", None)
                else None
            )
            await credit_wallet(
                session,
                user,
                payment.amount,
                _wallet_topup_credit_reason(int(payment.id)),
                shop_id=topup_shop,
                idempotency_key=_wallet_topup_idempotency_key(int(payment.id)),
            )
        except Exception:
            payment.status = PaymentStatus.PENDING.value
            payment.reviewed_by = None
            payment.review_note = (
                payment.review_note or "wallet topup blocked: credit failed"
            )
            await uncount_deposit(session, topup_payment_id)
            await session.commit()
            raise
        await open_followup(session, FollowupKind.TOPUP, topup_payment_id)
        await session.commit()
        await _settle_topup_bonus(session, topup_payment_id)
        return None

    if not payment.order_id:
        raise ValueError("این پرداخت قبلاً تأیید شده")
    order = await session.get(Order, payment.order_id)
    if not order:
        raise ValueError("این پرداخت قبلاً تأیید شده")

    note = _order_note(order)
    is_mutation = is_mutation_order_note(note)
    if order.status == OrderStatus.DELIVERED.value or (
        bool(order.service_id) and not is_mutation
    ):
        # Truly complete — do not re-run delivery / notifications as a new approve.
        raise ValueError("این پرداخت قبلاً تأیید شده")

    # Heal a crashed delivery back to PAID so fulfill can claim again. A fresh DELIVERING
    # order may be mid-write in another worker: reopening it would run a second attempt.
    if order.status == OrderStatus.DELIVERING.value and not (
        bool(order.service_id) and not is_mutation
    ):
        with session.no_autoflush:
            healed = await session.execute(
                update(Order)
                .where(
                    Order.id == int(order.id),
                    Order.status == OrderStatus.DELIVERING.value,
                    Order.updated_at <= datetime.now(timezone.utc) - DELIVERING_STALE_AFTER,
                )
                .values(status=OrderStatus.PAID.value)
                .execution_options(synchronize_session=False)
            )
        await session.commit()
        await session.refresh(order)
        if healed.rowcount != 1 and order.status == OrderStatus.DELIVERING.value:
            raise ValueError(DELIVERY_IN_PROGRESS)

    if order.status in {
        OrderStatus.PENDING.value,
        OrderStatus.AWAITING_RECEIPT.value,
        OrderStatus.AWAITING_APPROVAL.value,
    }:
        # Payment already APPROVED but order never flipped to PAID (crash between
        # claims). Finish the PAID claim idempotently, then fulfill.
        await session.execute(
            update(Payment)
            .where(
                Payment.order_id == order.id,
                Payment.id != int(payment.id),
                Payment.status == PaymentStatus.PENDING.value,
            )
            .values(
                status=PaymentStatus.REJECTED.value,
                review_note=SUPERSEDED_NOTE,
            )
            .execution_options(synchronize_session=False)
        )
        paid_claim = await session.execute(
            update(Order)
            .where(
                Order.id == order.id,
                Order.status.in_(
                    [
                        OrderStatus.PENDING.value,
                        OrderStatus.AWAITING_RECEIPT.value,
                        OrderStatus.AWAITING_APPROVAL.value,
                    ]
                ),
            )
            .values(status=OrderStatus.PAID.value)
            .execution_options(synchronize_session=False)
        )
        if paid_claim.rowcount != 1:
            await session.refresh(order)
            if order.status not in {
                OrderStatus.PAID.value,
                OrderStatus.DELIVERING.value,
            }:
                raise ValueError("این سفارش قابل تأیید نیست")
        else:
            await session.commit()
            await session.refresh(order)

    if order.status == OrderStatus.PAID.value:
        return await fulfill_paid_order(session, order, attempt=attempt)

    raise ValueError("این پرداخت قبلاً تأیید شده")


async def _sync_payment_review_messages(
    session: AsyncSession, payment_id: int, *, bot=None
) -> None:
    try:
        from app.services.payment_review_messages import sync_review_messages

        async with session.begin_nested():
            await sync_review_messages(session, payment_id, bot=bot)
    except Exception:
        logger.warning("payment review sync failed payment=%s", payment_id, exc_info=True)


@outside_web_read_budget
async def approve_payment(
    session: AsyncSession,
    payment: Payment,
    reviewer_tg: int,
    *,
    bot=None,
    attempt: DeliveryAttempt | None = None,
    actor: StaffActor | None = None,
    reuse: DepositReuse | None = None,
) -> Order | None:
    """Approve a pending payment; ``actor`` (web) or ``reviewer_tg`` (bot) is written to the staff log.

    A receipt whose deposit was used before raises ``DepositError`` and stays pending; ``reuse`` is an
    authorized person's decision to accept it.
    """
    payment_id = int(payment.id)
    await assert_deposit_unused(session, payment, reuse)
    # DB-only claim: disable autoflush so a dirty in-memory status cannot
    # rewrite the row to pending before the conditional UPDATE runs.
    with session.no_autoflush:
        claim = await session.execute(
            update(Payment)
            .where(
                Payment.id == payment_id,
                Payment.status == PaymentStatus.PENDING.value,
            )
            .values(status=PaymentStatus.APPROVED.value, reviewed_by=reviewer_tg)
            .execution_options(synchronize_session=False)
        )
    if claim.rowcount != 1:
        # Force DB truth — expire_on_commit=False can keep a stale PENDING identity.
        fresh = (
            await session.execute(
                select(Payment)
                .where(Payment.id == payment_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if fresh and fresh.status == PaymentStatus.APPROVED.value:
            await _sync_payment_review_messages(session, payment_id, bot=bot)
            # Approved but credit/delivery may still be incomplete — resume safely.
            return await _resume_approved_payment(session, fresh, attempt=attempt)
        raise ValueError("این پرداخت قابل تأیید نیست")
    await session.refresh(payment)

    if payment.is_wallet_topup:
        user = await session.get(BotUser, payment.user_id)
        if not user:
            # Never leave an APPROVED top-up without a credit. Roll the claim
            # back so panel/bot can retry after the user row is restored.
            payment.status = PaymentStatus.PENDING.value
            payment.reviewed_by = None
            payment.review_note = (
                payment.review_note or "wallet topup blocked: bot user missing"
            )
            await session.commit()
            raise ValueError(
                "کاربر پرداخت‌کننده برای شارژ کیف پول یافت نشد — تأیید لغو شد"
            )
        # Before the credit, which commits: the deposit is counted exactly when the wallet is.
        await count_deposit(session, payment, actor=await reviewer_label(session, reviewer_tg, actor), reuse=reuse)
        try:
            topup_shop = (
                int(payment.wallet_shop_id)
                if getattr(payment, "wallet_shop_id", None)
                else None
            )
            await credit_wallet(
                session,
                user,
                payment.amount,
                _wallet_topup_credit_reason(int(payment.id)),
                shop_id=topup_shop,
                idempotency_key=_wallet_topup_idempotency_key(int(payment.id)),
            )
        except Exception:
            payment.status = PaymentStatus.PENDING.value
            payment.reviewed_by = None
            payment.review_note = (
                payment.review_note or "wallet topup blocked: credit failed"
            )
            await uncount_deposit(session, payment_id)
            await session.commit()
            raise
        decided_by = await record_payment_decision(
            session, payment, None, action=ACTION_APPROVE, reviewer_tg=reviewer_tg, actor=actor
        )
        await record_approval(session, payment, None, decided_by)
        await open_followup(session, FollowupKind.TOPUP, payment_id)
        await session.commit()
        await _settle_topup_bonus(session, payment_id)
        await _sync_payment_review_messages(session, payment_id, bot=bot)
        return None
    order = await session.get(Order, payment.order_id)
    if not order:
        await session.commit()
        await _sync_payment_review_messages(session, payment_id, bot=bot)
        return None
    # Order already fulfilled — roll THIS payment back to rejected (do not leave
    # a second APPROVED row that double-counts revenue).
    # Also block when service_id is set even if status was tampered away from
    # delivered (cancel/re-approve must never mint a second VPN user).
    note = _order_note(order)
    is_mutation = is_mutation_order_note(note)
    already_fulfilled = order.status in {
        OrderStatus.DELIVERED.value,
        OrderStatus.DELIVERING.value,
    } or (bool(order.service_id) and not is_mutation)
    if already_fulfilled:
        payment.status = PaymentStatus.REJECTED.value
        payment.review_note = payment.review_note or "order already delivered"
        await session.commit()
        await _sync_payment_review_messages(session, payment_id, bot=bot)
        raise ValueError("این سفارش قبلاً تحویل شده")
    # Reject sibling pending payments before committing the PAID claim
    await session.execute(
        update(Payment)
        .where(
            Payment.order_id == order.id,
            Payment.id != payment_id,
            Payment.status == PaymentStatus.PENDING.value,
        )
        .values(
            status=PaymentStatus.REJECTED.value,
            review_note=SUPERSEDED_NOTE,
        )
        .execution_options(synchronize_session=False)
    )
    # Atomic PAID claim — exclude already-PAID so a concurrent wallet pay wins
    paid_claim = await session.execute(
        update(Order)
        .where(
            Order.id == order.id,
            Order.status.in_(
                [
                    OrderStatus.PENDING.value,
                    OrderStatus.AWAITING_RECEIPT.value,
                    OrderStatus.AWAITING_APPROVAL.value,
                ]
            ),
        )
        .values(status=OrderStatus.PAID.value)
        .execution_options(synchronize_session=False)
    )
    if paid_claim.rowcount != 1:
        await session.refresh(order)
        if order.status in {
            OrderStatus.PAID.value,
            OrderStatus.DELIVERING.value,
            OrderStatus.DELIVERED.value,
        }:
            # Another path already claimed payment — reject this approve
            payment.status = PaymentStatus.REJECTED.value
            payment.review_note = payment.review_note or "order already paid"
            await session.commit()
            await _sync_payment_review_messages(session, payment_id, bot=bot)
            raise ValueError("این سفارش قبلاً پرداخت شده")
        # Rejected or cancelled: the claim above already marked this payment approved, and
        # committing that would leave revenue with no delivery. Close the receipt instead.
        payment.status = PaymentStatus.REJECTED.value
        payment.review_note = payment.review_note or STALE_RECEIPT_NOTE
        await session.commit()
        await _sync_payment_review_messages(session, payment_id, bot=bot)
        raise ValueError(ORDER_CLOSED_TEXT)
    decided_by = await record_payment_decision(
        session, payment, order, action=ACTION_APPROVE, reviewer_tg=reviewer_tg, actor=actor
    )
    await record_approval(session, payment, order, decided_by)
    await count_deposit(session, payment, actor=decided_by.label if decided_by else None, reuse=reuse)
    await session.commit()
    await session.refresh(order)
    await _sync_payment_review_messages(session, payment_id, bot=bot)
    return await fulfill_paid_order(session, order, attempt=attempt)


async def reject_payment(
    session: AsyncSession,
    payment: Payment,
    reviewer_tg: int,
    note: str = "",
    *,
    reason: RejectReason = STAFF_CLEANUP,
    bot=None,
    actor: StaffActor | None = None,
    sync_review_cards: bool = True,
) -> None:
    """Reject a pending payment; ``actor`` (web) or ``reviewer_tg`` (bot) is written to the staff log.

    ``reason`` is why a person refused this receipt; without one the rejection says nothing about the
    customer. The reason's title is stored as the note, for staff only.

    ``sync_review_cards=False`` leaves the staff review cards to the caller, which a bulk rejection
    updates after all its rows are committed instead of making Telegram calls per row.
    """
    payment_id = int(payment.id)
    with session.no_autoflush:
        claim = await session.execute(
            update(Payment)
            .where(
                Payment.id == payment_id,
                Payment.status == PaymentStatus.PENDING.value,
            )
            .values(
                status=PaymentStatus.REJECTED.value,
                reviewed_by=reviewer_tg,
                review_note=note or reason.title,
                reject_reason_code=reason.code,
            )
            .execution_options(synchronize_session=False)
        )
    if claim.rowcount != 1:
        if sync_review_cards:
            await _sync_payment_review_messages(session, payment_id, bot=bot)
        raise ValueError("این پرداخت قابل رد نیست")
    if payment.order_id:
        rejected = await session.execute(
            update(Order)
            .where(
                Order.id == payment.order_id,
                Order.status.in_(
                    [
                        OrderStatus.PENDING.value,
                        OrderStatus.AWAITING_RECEIPT.value,
                        OrderStatus.AWAITING_APPROVAL.value,
                    ]
                ),
            )
            .values(status=OrderStatus.REJECTED.value)
            .execution_options(synchronize_session=False)
        )
        rejected_order = await session.get(Order, int(payment.order_id))
        # An order another payment already paid keeps its price and its discount code.
        if rejected_order is not None and rejected.rowcount == 1:
            await release_rejected_order_holds(session, rejected_order)
    order = await session.get(Order, int(payment.order_id)) if payment.order_id else None
    decided_by = await record_payment_decision(
        session, payment, order, action=ACTION_REJECT, reviewer_tg=reviewer_tg, actor=actor
    )
    await record_rejection(session, payment, order, reason, decided_by)
    if reason.code == CODE_FAKE:
        await block_after_fakes(session, payment_shop_id(payment, order), int(payment.user_id))
    await session.commit()
    if sync_review_cards:
        await _sync_payment_review_messages(session, payment_id, bot=bot)


_MANUAL_CANCEL_STATUSES = frozenset(
    {
        OrderStatus.PENDING.value,
        OrderStatus.AWAITING_RECEIPT.value,
        OrderStatus.AWAITING_APPROVAL.value,
        OrderStatus.REJECTED.value,
    }
)


async def cancel_order(
    session: AsyncSession, order: Order, *, note: str = "", only_if: ColumnElement[bool] | None = None
) -> Order:
    """Manually cancel an unpaid order; reject sibling pending payments.

    ``only_if`` adds a condition to the atomic status claim (a customer's own cancel adds «nothing paid»).

    Paid / delivering / delivered orders cannot be cancelled from the panel
    (would orphan provisioned services / skip refunds). Also blocked when a
    service was already linked or a payment was already approved — cancel then
    re-approve must never become a second delivery path.
    """
    order_id = int(order.id)
    note_txt = _order_note(order)
    is_mutation = is_mutation_order_note(note_txt)
    if order.service_id and not is_mutation:
        raise ValueError("این سفارش قبلاً تحویل شده و قابل لغو نیست")
    approved = (
        await session.execute(
            select(Payment.id)
            .where(
                Payment.order_id == order_id,
                Payment.status == PaymentStatus.APPROVED.value,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if approved is not None:
        raise ValueError("پرداخت تأییدشده دارد — قابل لغو نیست")
    cond = [
        Order.id == order_id,
        Order.status.in_(tuple(_MANUAL_CANCEL_STATUSES)),
    ]
    if not is_mutation:
        cond.append(Order.service_id.is_(None))
    if only_if is not None:
        cond.append(only_if)
    with session.no_autoflush:
        claim = await session.execute(
            update(Order)
            .where(*cond)
            .values(status=OrderStatus.CANCELLED.value)
            .execution_options(synchronize_session=False)
        )
    if claim.rowcount != 1:
        raise ValueError("این سفارش قابل لغو نیست")
    reject_note = (note or "").strip() or "web order cancel"
    await session.execute(
        update(Payment)
        .where(
            Payment.order_id == order_id,
            Payment.status == PaymentStatus.PENDING.value,
        )
        .values(status=PaymentStatus.REJECTED.value, review_note=reject_note)
        .execution_options(synchronize_session=False)
    )
    await session.refresh(order)
    await release_unpaid_order_holds(session, order, reason=reject_note)
    await session.commit()
    await session.refresh(order)
    return order


async def reject_order(session: AsyncSession, order: Order, *, note: str = "") -> Order:
    """Reject an unpaid order (and pending payments) without going through a payment row."""
    order_id = int(order.id)
    with session.no_autoflush:
        claim = await session.execute(
            update(Order)
            .where(
                Order.id == order_id,
                Order.status.in_(
                    (
                        OrderStatus.PENDING.value,
                        OrderStatus.AWAITING_RECEIPT.value,
                        OrderStatus.AWAITING_APPROVAL.value,
                    )
                ),
            )
            .values(status=OrderStatus.REJECTED.value)
            .execution_options(synchronize_session=False)
        )
    if claim.rowcount != 1:
        raise ValueError("این سفارش قابل رد نیست")
    reject_note = (note or "").strip() or "web order reject"
    await session.execute(
        update(Payment)
        .where(
            Payment.order_id == order_id,
            Payment.status == PaymentStatus.PENDING.value,
        )
        .values(status=PaymentStatus.REJECTED.value, review_note=reject_note)
        .execution_options(synchronize_session=False)
    )
    await session.refresh(order)
    await release_rejected_order_holds(session, order)
    if (order.note or "").startswith("reseller_app:"):
        from app.services.resellers import cancel_application_for_order

        await cancel_application_for_order(
            session, order, reason=reject_note, commit=False
        )
    await session.commit()
    await session.refresh(order)
    return order


@outside_web_read_budget
async def _reward_new_sale(session: AsyncSession, order: Order) -> bool:
    """The rewards of a committed new sale. Each is best effort, and a failed one rolls the shared
    session back so the next one (cashback last) still runs. False when one must run again."""
    order_id = int(order.id)
    try:
        bonus_paid = await _maybe_pay_referral_bonus(session, order)
    except Exception:
        logger.warning("referral bonus step failed order=%s", order_id, exc_info=True)
        await rollback_and_reload(session, order)
        bonus_paid = False
    steps = [
        bonus_paid,
        await _loyalty_after_delivery(session, order),
        await grant_after_delivery(session, order),
        await cashback_gift_after_delivery(session, order),
        await reward_after_delivery(session, order),
        await gift_after_delivery(session, order),
        await issue_after_delivery(session, order),
        await _issue_referrer_coupon(session, order),
    ]
    await record_order_funnel(session, order, STEP_DELIVERED, key=f"delivered:order:{order.id}")
    return all(steps)


async def _loyalty_after_delivery(session: AsyncSession, order: Order) -> bool:
    """Use up the order's loyalty discount and give its points; False when it failed."""
    order_id = int(order.id)
    try:
        from app.services.loyalty import consume_loyalty_discount_for_order, on_order_delivered

        await consume_loyalty_discount_for_order(session, order)
        await session.commit()
        await on_order_delivered(session, order)
    except Exception:
        logger.warning("loyalty on_order_delivered failed order=%s", order_id, exc_info=True)
        await rollback_and_reload(session, order)
        return False
    return True


async def _reward_renewal(session: AsyncSession, order: Order) -> bool:
    """The rewards of a committed renewal; False when one must run again.

    A plan change only uses up its points discount: a fixed reward could pay the whole difference back.
    """
    if is_plan_change(order.note):
        return await _loyalty_after_delivery(session, order)
    return all([
        await _loyalty_after_delivery(session, order),
        await grant_after_delivery(session, order),
        await cashback_gift_after_delivery(session, order),
        await reward_after_delivery(session, order),
        await issue_after_delivery(session, order),
    ])


async def _settle_delivery_rewards(
    session: AsyncSession, order: Order, reward: Callable[[AsyncSession, Order], Awaitable[bool]]
) -> None:
    """Run the reward steps; the follow-up row written with the delivery goes only when all succeeded."""
    if await reward(session, order):
        await close_followup(session, FollowupKind.DELIVERY, int(order.id))
        await session.refresh(order)


async def replay_delivery_rewards(session: AsyncSession, order_id: int) -> bool:
    """Repeat the reward steps of a delivered order; True when nothing is left to do.

    A sale that was voided or cancelled in the meantime earns nothing any more.
    """
    order = await session.scalar(
        select(Order).where(Order.id == int(order_id))
        .options(selectinload(Order.user), selectinload(Order.plan)).execution_options(populate_existing=True)
    )
    if order is None or order.status != OrderStatus.DELIVERED.value or is_gift_order(order):
        return True
    service = await session.get(UserService, int(order.service_id)) if order.service_id else None
    if service is not None and (service.is_cancelled or service.cancellation_pending):
        return bool(service.is_cancelled)
    note = _order_note(order)
    if note.startswith("renew:"):
        return await _reward_renewal(session, order)
    if is_mutation_order_note(note):
        from app.services.service_addons import reward_addon_sale  # service_addons imports orders

        return await reward_addon_sale(session, order)
    return await _reward_new_sale(session, order)


async def deliver_order(
    session: AsyncSession, order: Order, *, attempt: DeliveryAttempt | None = None
) -> Order:
    """Create the panel user(s) of a paid order; ``attempt`` learns what a failure left behind."""
    order_id = int(order.id)
    note = _order_note(order)
    # Defense-in-depth: mutation orders must never be sealed by mint-delivery.
    # Callers should use fulfill_paid_order; this guard prevents silent no-ops
    # that look like "wrong package" / "addon not applied".
    if is_mutation_order_note(note):
        raise ValueError(
            "این سفارش تمدید/افزونه/نمایندگی است — از مسیر fulfill استفاده کنید"
        )
    # If a prior delivery already linked services (even after status tampering),
    # never mint another PG user — just seal the order as delivered.
    if order.service_id:
        if order.status != OrderStatus.DELIVERED.value:
            order.status = OrderStatus.DELIVERED.value
            await session.commit()
            await session.refresh(order)
        return order
    prior = (
        await session.execute(
            select(UserService)
            .where(
                UserService.remark == f"order:{order_id}",
                UserService.bot_user_id == order.user_id,
            )
            .order_by(UserService.id.asc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if prior is not None:
        order.service_id = prior.id
        order.status = OrderStatus.DELIVERED.value
        await session.commit()
        await session.refresh(order)
        return order
    # Atomic delivery claim: the status flip is the mutex.
    with session.no_autoflush:
        claim = await session.execute(
            update(Order)
            .where(
                Order.id == order_id,
                Order.status == OrderStatus.PAID.value,
                Order.service_id.is_(None),
            )
            .values(status=OrderStatus.DELIVERING.value)
            .execution_options(synchronize_session=False)
        )
    if claim.rowcount != 1:
        order = (
            await session.execute(
                select(Order)
                .where(Order.id == order_id)
                .options(selectinload(Order.plan), selectinload(Order.user))
            )
        ).scalar_one()
        if order.status == OrderStatus.DELIVERED.value:
            return order
        if order.service_id:
            order.status = OrderStatus.DELIVERED.value
            await session.commit()
            await session.refresh(order)
            return order
        raise ValueError("سفارش قابل تحویل نیست")
    await session.commit()
    order = (
        await session.execute(
            select(Order)
            .where(Order.id == order_id)
            .options(selectinload(Order.plan), selectinload(Order.user))
        )
    ).scalar_one()
    plan = order.plan
    if not plan:
        order.status = OrderStatus.PAID.value
        await session.commit()
        raise ValueError("plan missing")

    async def _release_delivery_claim() -> None:
        await session.execute(
            update(Order)
            .where(
                Order.id == order_id,
                Order.status == OrderStatus.DELIVERING.value,
            )
            .values(status=OrderStatus.PAID.value)
            .execution_options(synchronize_session=False)
        )
        await session.commit()

    panel = {"touched": False, "orphan": False}
    try:
        # Shop deliveries authenticate as the reseller's PG admin (role limits apply).
        # Platform orders use the owner client.
        if order.reseller_id:
            from app.services.pasarguard import get_pg_for_reseller

            pg = await get_pg_for_reseller(session, int(order.reseller_id))
        else:
            pg = get_pg()
        qty = order_quantity(order)

        pg_owner, pg_role_id = await _reseller_pg_link(session, order.reseller_id)
        data_limit = None
        expire = None
        if plan.data_limit_gb is not None:
            data_limit = int(plan.data_limit_gb * (1024**3))
        if plan.duration_days:
            expire = int(time.time()) + plan.duration_days * 86400
        hwid_value = plan_hwid_value(plan)
        # A first-connection plan creates the user on hold; ``expire`` stays the period the
        # role gate checks, as PasarGuard checks the on-hold period against the same bounds.
        on_hold = delivery_on_hold(plan, now_ts=int(time.time()))

        # Reseller shop orders must always quota-check + assign ownership.
        # Creating as owner without set_owner would bypass PasarGuard max_users.
        if order.reseller_id:
            try:
                await _assert_plan_provision(session, int(order.reseller_id), plan, quantity=qty)
            except ProvisionError as e:
                raise ShopCannotDeliver(e.message) from e

        from app.services.pasarguard import build_user_create_payload, parse_group_ids

        group_ids = None
        if not plan.pg_template_id:
            group_ids = parse_group_ids(getattr(plan, "pg_group_ids", None))
            if not group_ids and not plan_uses_panel_groups(plan):
                raise ValueError(
                    "هیچ گروهی برای ساخت کاربر انتخاب نشده — در وب‌پنل برای پلن، گروه پاسارگارد را انتخاب کنید"
                )

        volume_hold, payg_charge = await _hold_and_charge_delivery(
            session, order, plan, pg, data_limit=data_limit, quantity=qty
        )
        created_pg_ids: list[int] = []
        services: list[UserService] = []

        chosen_name = (getattr(order, "requested_username", None) or None) if qty == 1 else None

        async def _username(name: str | None) -> str:
            # ``{id}`` = order id (catalog); ``buyer_id`` resolves ``{username}``.
            return await generate_pg_username(
                session,
                user_id=int(order.id),
                buyer_id=int(order.user_id),
                plan=plan,
                reseller_id=order.reseller_id,
                user=order.user,
                chosen_name=name,
            )

        async def _create_panel_user(username: str, note: str) -> dict:
            panel["touched"] = True
            if plan.pg_template_id:
                payload = {
                    "username": username,
                    "user_template_id": plan.pg_template_id,
                    "note": note,
                }
                pg_user = await pg.create_user_from_template(payload)
            else:
                try:
                    pg_user = await pg.create_user(
                        build_user_create_payload(
                            username=username,
                            group_ids=group_ids or [],
                            data_limit=data_limit,
                            expire_ts=expire,
                            hwid_limit=hwid_value,
                            note=note,
                            on_hold=on_hold,
                        )
                    )
                except PasarGuardError as exc:
                    raise explain_missing_group(exc, group_ids or []) from exc
            return pg_user

        async def _create_one(index: int) -> UserService:
            username = await _username(chosen_name)
            note = build_panel_user_note(
                order_id=int(order.id),
                telegram_id=getattr(order.user, "telegram_id", None),
                telegram_username=getattr(order.user, "username", None),
                index=index,
                quantity=qty,
            )
            attempt_name = chosen_name

            async def _next_username() -> str:
                nonlocal attempt_name
                attempt_name = chosen_name_variant(attempt_name)
                return await _username(attempt_name)

            pg_user, username = await create_with_name_fallback(
                lambda name: _create_panel_user(name, note),
                username,
                regenerate=_next_username if chosen_name else None,
            )
            pg_uid = pg_user.get("id")
            if pg_uid:
                created_pg_ids.append(int(pg_uid))
            if plan_uses_panel_groups(plan):
                # After recording the id, so the rollback below deletes the groupless user.
                assert_panel_assigned_group(pg_user)
            followup = template_followup_payload(
                plan, is_custom=_order_note(order) == CUSTOM_ORDER_NOTE, data_limit=data_limit, expire_ts=expire
            )
            if followup and pg_uid:
                applied = await pg.modify_user_by_id(int(pg_uid), followup)
                if isinstance(applied, dict):
                    pg_user = {**pg_user, **applied}
            # When creating via the shop's own PG admin, ownership is already that admin.
            # set_owner is only needed for the legacy owner-token path (no stored password).
            # With get_pg_for_reseller we skip transfer.
            if order.reseller_id and getattr(pg, "_login_username", None) is None:
                owner_name = (pg_owner or "").strip()
                if not owner_name or not pg_uid:
                    raise ValueError(
                        "کاربر ساخته شد ولی مالکیت قابل تنظیم نیست — تحویل لغو شد"
                    )
                await pg.set_owner_by_id(int(pg_uid), owner_name)
            elif order.reseller_id and not pg_uid:
                raise ValueError("ساخت کاربر پاسارگارد شناسه برنگرداند — تحویل لغو شد")

            sub_url = user_subscription_url(pg_user if isinstance(pg_user, dict) else None)
            service = UserService(
                bot_user_id=order.user_id,
                plan_id=plan.id,
                pg_user_id=pg_uid,
                pg_username=pg_user.get("username", username),
                subscription_url=sub_url,
                subscription_token=extract_sub_token(sub_url),
                remark=f"order:{order.id}",
                shop_id=order.reseller_id,
            )
            from app.services.bot_user_admin import sync_service_quota_cache

            plan_days = int(getattr(plan, "duration_days", 0) or 0) or None
            if isinstance(pg_user, dict):
                sync_service_quota_cache(
                    service, pg_user, fallback_duration_days=plan_days
                )
            else:
                sync_service_quota_cache(
                    service,
                    expire_ts=expire,
                    data_limit_bytes=data_limit,
                    fallback_duration_days=plan_days,
                )
            session.add(service)
            await mark_replaced_services(session, service.pg_user_id, service.pg_username)
            await session.flush()
            await ensure_member(session, order.user_id, order.reseller_id)
            return service

        try:
            for i in range(1, qty + 1):
                services.append(await _create_one(i))
        except Exception as exc:
            # Roll back PG users created so far (atomic wholesale delivery)
            for pg_uid in reversed(created_pg_ids):
                try:
                    await pg.delete_user_by_id(int(pg_uid))
                except Exception:
                    # The created user stays on the panel: a retry must not create another.
                    panel["orphan"] = True
                    logger.warning("deliver_order: rollback delete failed order=%s", order_id, exc_info=True)
            # Drop flushed UserService rows so _release_delivery_claim() commit
            # cannot leave orphans pointing at deleted PG users.
            for svc in list(services):
                try:
                    await session.delete(svc)
                except Exception:
                    logger.debug("deliver_order: ignored failure", exc_info=True)
            services.clear()
            # After the deletes, so this commit cannot persist services of deleted panel users.
            await settle_failed_hold(session, volume_hold, exc, panel_touched=panel["touched"])
            await settle_failed_charge(session, payg_charge, exc, panel_touched=panel["touched"])
            raise

        order.service_id = services[0].id if services else None
        order.status = OrderStatus.DELIVERED.value
        # The panel has the volume: its hold and the charge settle in the same commit.
        await grant_volume_hold(session, volume_hold)
        await finish_charge(session, payg_charge, commit=False)
        # A gift service is not a sale: it earns no points, cashback, invite gift or coupon.
        is_sale = not is_gift_order(order)
        if is_sale:
            await open_followup(session, FollowupKind.DELIVERY, order_id)
        await session.commit()
        await session.refresh(order)
        if is_sale:
            await _settle_delivery_rewards(session, order, _reward_new_sale)
        return order
    except Exception as exc:
        if attempt is not None:
            # Fail closed: only a definite refusal proves the panel created nothing.
            attempt.panel_may_hold_account = bool(panel.get("orphan")) or (
                panel["touched"] and not is_hard_panel_rejection(exc) and not is_unsent_panel_request(exc)
            )
        try:
            await _release_delivery_claim()
        except Exception:
            logger.debug("deliver_order: ignored failure", exc_info=True)
        raise


async def create_with_name_fallback(
    create: Callable[[str], Awaitable[dict]],
    username: str,
    *,
    regenerate: Callable[[], Awaitable[str]] | None,
) -> tuple[dict, str]:
    """Create the panel user; a chosen name the panel already holds gets the next number.

    Returns the panel reply and the username actually used. The panel answers 409 before
    creating anything, so each retry cannot duplicate a user, and a paid order is
    never left undelivered because of the buyer's name.
    """
    candidate = username
    for attempt in range(NAME_FALLBACK_TRIES + 1):
        try:
            return await create(candidate), candidate
        except PasarGuardError as exc:
            if regenerate is None or exc.status_code != USERNAME_TAKEN_STATUS or attempt == NAME_FALLBACK_TRIES:
                raise
            logger.info("chosen service name taken on the panel; adding a number")
        candidate = await regenerate()
    raise AssertionError("unreachable")  # pragma: no cover - the loop returns or raises


MIN_TOPUP_AMOUNT = 1000
# Soft ceiling to prevent absurd pending top-ups / receipt spam.
MAX_TOPUP_AMOUNT = 500_000_000


async def create_wallet_topup(
    session: AsyncSession,
    user_id: int,
    amount: int,
    *,
    method: str = PaymentMethod.CARD.value,
    wallet_shop_id: int | None = None,
) -> Payment:
    if amount < MIN_TOPUP_AMOUNT:
        raise ValueError("حداقل مبلغ شارژ ۱۰۰۰ است")
    if amount > MAX_TOPUP_AMOUNT:
        raise ValueError("مبلغ شارژ بیش از حد مجاز است")
    from app.services.users import current_shop_reseller_id

    # Capture bot context at creation — settlement must not re-infer from
    # sticky user.reseller_id (that minted platform balance via shop keys).
    if wallet_shop_id is None:
        wallet_shop_id = current_shop_reseller_id()
    shop_id = int(wallet_shop_id) if wallet_shop_id else None
    await assert_method_open(session, shop_id, int(user_id), method)
    await assert_open_topup_room(session, user_id=int(user_id), shop_id=shop_id)
    payment = Payment(
        user_id=user_id,
        amount=amount,
        method=method,
        status=PaymentStatus.PENDING.value,
        is_wallet_topup=True,
        wallet_shop_id=shop_id,
    )
    session.add(payment)
    await session.commit()
    await session.refresh(payment)
    return payment


async def assert_shop_can_renew(session: AsyncSession, shop_id: int, service: UserService, terms: dict) -> None:
    """Refuse a renewal or a plan change the shop could not deliver now: closed, full or out of balance."""
    await assert_service_change_open(session, shop_id)
    await _assert_renewal_volume_available(session, shop_id, service, terms)
    await _assert_affordable(session, shop_id, _sold_change(terms))


async def renew_service_with_plan(
    session: AsyncSession,
    *,
    user_id: int,
    service: UserService,
    plan: Plan,
    commit: bool = True,
    request_key: str | None = None,
    expected_price: int | None = None,
    expected_terms: dict | None = None,
    free: bool = False,
) -> Order:
    """Create a pending renewal order. Caller shows pay_methods (or uses pay_with_wallet).

    ``expected_terms`` are the terms the buyer's preview showed: an order is frozen only on those,
    so a plan, category or template change since the preview asks for a new one. ``free`` is a renewal staff give away.
    """
    from app.services.service_renewals import PREVIEW_STALE, validate_renewal_selection

    shop_rid = _shop_reseller_id()
    if request_key is not None:
        if not isinstance(request_key, str) or len(request_key) != 32 or any(c not in string.hexdigits for c in request_key):
            raise ValueError("شناسه درخواست تمدید نامعتبر است")
        existing = await session.scalar(select(Order).where(Order.renewal_request_key == request_key))
        if existing is not None:
            if (existing.user_id, existing.service_id, existing.plan_id, existing.reseller_id) != (user_id, service.id, plan.id, shop_rid):
                raise ValueError("درخواست تمدید نامعتبر است")
            return existing
    terms = await validate_renewal_selection(
        session, user_id=user_id, service=service, plan=plan, shop_id=shop_rid,
    )
    if expected_terms is not None and terms != expected_terms:
        raise ValueError(PREVIEW_STALE)
    if shop_rid is not None:
        await assert_shop_can_renew(session, int(shop_rid), service, terms)

    quote = await quote_product(session, plan, shop_id=shop_rid)
    assert_expected_price(quote, expected_price)
    order = Order(
        user_id=user_id,
        plan_id=plan.id,
        amount=0 if free else quote.price,
        status=OrderStatus.PENDING.value,
        note=f"renew:{service.id}",
        service_id=service.id,
        reseller_id=shop_rid,
        renewal_snapshot=json.dumps(terms),
        renewal_request_key=request_key,
    )
    if request_key is None:
        session.add(order)
    else:
        try:
            async with session.begin_nested():
                session.add(order)
                await session.flush()
        except IntegrityError:
            existing = await session.scalar(select(Order).where(Order.renewal_request_key == request_key))
            if existing is None:
                raise
            if (existing.user_id, existing.service_id, existing.plan_id, existing.reseller_id) != (user_id, service.id, plan.id, shop_rid):
                raise ValueError("درخواست تمدید نامعتبر است") from None
            return existing
    if not free:
        await apply_automatic_discounts(session, order)
    if commit:
        await session.commit()
        await session.refresh(order)
    else:
        await session.flush()
    return order


@dataclass(slots=True)
class _RenewalRun:
    """Mutable state of one ``apply_renewal`` attempt, shared with its failure path."""

    snapshot: dict | None
    had_saved_target: bool
    write_attempted: bool


async def _assert_renewal_matches_service(session: AsyncSession, order: Order, service: UserService) -> None:
    from app.services.service_automation import service_shop_id

    if (
        order.user_id != service.bot_user_id or order.service_id != service.id
        or await service_shop_id(session, service) != order.reseller_id
    ):
        raise ValueError("سفارش و سرویس تمدید متعلق به یک فروشگاه و مشتری نیستند")
    if not service.pg_user_id or (service.remark or "").strip() == "linked":
        raise ValueError("تمدید این سرویس ممکن نیست")


async def _claim_renewal_order(session: AsyncSession, order: Order, service: UserService) -> bool:
    """Atomically move a paid renewal to DELIVERING; False means it was already delivered."""
    from app.services.service_cancellations import lock_service_mutation

    order_id = int(order.id)
    try:
        with session.no_autoflush:
            await lock_service_mutation(session, service.id)
            claim = await session.execute(
                update(Order)
                .where(Order.id == order_id, Order.status == OrderStatus.PAID.value)
                .values(status=OrderStatus.DELIVERING.value, service_mutation_pending=True)
                .execution_options(synchronize_session=False)
            )
    except IntegrityError as exc:
        await session.rollback()
        await session.refresh(order)
        raise ValueError("تغییر دیگری برای این سرویس در حال انجام یا بررسی است") from exc
    if claim.rowcount != 1:
        await session.refresh(order)
        if order.status == OrderStatus.DELIVERED.value:
            return False
        raise ValueError("سفارش تمدید قابل پردازش نیست")
    await session.commit()
    await session.refresh(order)
    return True


async def _release_renewal_claim(session: AsyncSession, order: Order, run: _RenewalRun) -> None:
    """Return a DELIVERING renewal to PAID; keep the quota lock once a panel write may have happened."""
    await session.execute(
        update(Order)
        .where(Order.id == int(order.id), Order.status == OrderStatus.DELIVERING.value)
        .values(status=OrderStatus.PAID.value, service_mutation_pending=bool(run.snapshot and run.write_attempted))
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    await session.refresh(order)


async def _renewal_panel_client(session: AsyncSession, order: Order, service: UserService):
    if order.reseller_id:
        from app.services.pasarguard import get_pg_for_reseller

        pg = await get_pg_for_reseller(session, int(order.reseller_id))
    else:
        pg = get_pg()
    if not service.pg_user_id:
        raise ValueError("service has no panel user")
    return for_service(pg, service)


async def _renewal_targets(pg, service: UserService, plan: Plan, snapshot: dict | None):
    """Return ``(payload, data_limit, expire, gate_expire)``.

    ``payload`` is the absolute panel target for snapshot renewals (``None`` for
    legacy orders); ``gate_expire`` is the expiry used for the reseller
    provisioning gate, which counts an on-hold duration from now.
    """
    if snapshot is None:
        data_limit = int(plan.data_limit_gb * (1024**3)) if plan.data_limit_gb is not None else None
        expire = int(time.time()) + plan.duration_days * 86400 if plan.duration_days else None
        return None, data_limit, expire, expire
    if snapshot.get("version") != 1 and not is_in_period(snapshot):
        raise ValueError("اطلاعات سفارش تمدید نامعتبر است")
    payload = snapshot.get("target")
    if payload is None:
        info = await pg.get_user_by_id(service.pg_user_id)
        result = _planned_period(info, snapshot)
        payload = result["payload"]
        if is_switched_off(info):
            # Turned off by staff after the customer paid: the new period waits until staff turn it on.
            payload["status"] = DISABLED
        # Saved with the target before the panel write, so a retry keeps the same period start.
        snapshot["period_start"] = result.get("period_start")
        if is_in_period(snapshot):
            snapshot["previous_limit"] = result["previous_limit"]
    gate_expire = payload["expire"]
    if payload.get("on_hold_expire_duration"):
        gate_expire = int(time.time()) + payload["on_hold_expire_duration"]
    return payload, payload["data_limit"], payload["expire"], gate_expire


async def _assert_renewal_provision_gate(
    session: AsyncSession, order: Order, plan: Plan, run: _RenewalRun,
    *, data_limit: int | None, gate_expire: int | None, hwid_limit: int | None = None, to_on_hold: bool = False,
) -> None:
    if not order.reseller_id:
        return
    pg_owner, pg_role_id = await _reseller_pg_link(session, order.reseller_id)
    try:
        await assert_provision_renew(
            session,
            reseller_user_id=int(order.reseller_id),
            pg_admin_username=pg_owner,
            pg_role_id=pg_role_id,
            data_limit=data_limit,
            expire_ts=gate_expire,
            hwid_limit=hwid_limit,
            from_template=bool(plan.pg_template_id) if run.snapshot is None else False,
            to_on_hold=to_on_hold,
        )
    except ProvisionError as e:
        raise ShopCannotDeliver(e.message) from e


async def _started_on_hold_renewal(pg, service: UserService, snapshot: dict, payload: dict) -> dict | None:
    """Return the live panel user when an earlier attempt already applied the on-hold target.

    ``None`` means the user is still on hold, so the target must be written.
    Anything that does not match the saved target needs operator review.
    """
    from app.services.formatting import hold_duration_from_info, is_on_hold_status, parse_expire
    from app.services.service_live_info import validate_service_info
    from app.services.service_renewals import RenewalPendingReview

    live = validate_service_info(await pg.get_user_by_id(service.pg_user_id))
    if live.get("error"):
        raise RenewalPendingReview()
    if is_on_hold_status(live["status"]):
        return None
    live_expire = parse_expire(live.get("expire", live.get("expire_date")))
    duration = payload["on_hold_expire_duration"]
    started_expire = int(live_expire.timestamp()) if live_expire else 0
    matches_target = (
        live["status"] == "active"
        and int(live["data_limit"] or 0) == payload["data_limit"]
        and hold_duration_from_info(live) == duration
        and snapshot["prepared_at"] + duration - 1 <= started_expire <= int(time.time()) + duration + 1
    )
    if not matches_target:
        raise RenewalPendingReview()
    return live


async def _write_renewal_target(
    session: AsyncSession, order: Order, pg, service: UserService, run: _RenewalRun, payload: dict,
) -> dict:
    """Freeze the absolute target on the order, then write it to the panel."""
    snapshot = run.snapshot
    snapshot["target"] = payload
    if not run.had_saved_target:
        snapshot["prepared_at"] = int(time.time())
    order.renewal_snapshot = json.dumps(snapshot)
    await session.commit()
    # From here a retry must reuse the saved target instead of recomputing it.
    run.write_attempted = True
    await make_room_for_device_limit(pg, service.pg_user_id, payload.get("hwid_limit"))
    pg_user = None
    if run.had_saved_target and payload["status"] == "on_hold":
        pg_user = await _started_on_hold_renewal(pg, service, snapshot, payload)
    if pg_user is None:
        pg_user = await pg.modify_user_by_id(service.pg_user_id, payload)
    return {**payload, **(pg_user if isinstance(pg_user, dict) else {})}


async def _write_legacy_renewal(pg, service: UserService, plan: Plan, *, data_limit: int | None, expire: int | None):
    if plan.pg_template_id:
        return await pg.modify_user_with_template(service.pg_user_id, {"user_template_id": plan.pg_template_id})
    return await pg.modify_user_by_id(
        service.pg_user_id, {"status": "active", "data_limit": data_limit, "expire": expire},
    )


def _record_renewed_service(
    service: UserService, plan: Plan, pg_user, run: _RenewalRun, *, data_limit: int | None, expire: int | None,
) -> None:
    from app.services.bot_user_admin import sync_service_quota_cache

    sub_url = user_subscription_url(pg_user if isinstance(pg_user, dict) else None) or service.subscription_url
    service.subscription_url = sub_url
    service.subscription_token = extract_sub_token(sub_url)
    service.plan_id = plan.id
    service.notified_expire = False
    service.notified_traffic = False
    seconds = run.snapshot["duration_seconds"] if run.snapshot else int(getattr(plan, "duration_days", 0) or 0) * 86400
    plan_days = seconds // 86400 or None
    if isinstance(pg_user, dict):
        sync_service_quota_cache(service, pg_user, fallback_duration_days=plan_days)
    else:
        sync_service_quota_cache(
            service, expire_ts=expire, data_limit_bytes=data_limit, fallback_duration_days=plan_days,
        )
    _record_period_start(service, run.snapshot, data_limit=data_limit)


def _record_period_start(service: UserService, snapshot: dict | None, *, data_limit: int | None) -> None:
    """Open the new period on the service (legacy orders without a snapshot keep raw numbers)."""
    if is_in_period(snapshot) and data_limit:
        return
    start = (snapshot or {}).get("period_start")
    if not isinstance(start, dict):
        clear_period_start(service)
        return
    record_period_start(
        service, used=start.get("used"), lifetime=start.get("lifetime"), finite_limit=bool(data_limit),
    )


async def _notify_renewal_delivered(session: AsyncSession, order: Order) -> None:
    await _settle_delivery_rewards(session, order, _reward_renewal)
    await queue_auto_renew_offer(session, order)


async def _release_failed_renewal(session: AsyncSession, order: Order, run: _RenewalRun, exc: Exception) -> bool:
    """Undo the claim after a failed attempt; True when the panel outcome is unknown."""
    from app.services.pasarguard import PasarGuardError

    # A rejected request has a known outcome; transport and DB failures do not.
    rejected = isinstance(exc, PasarGuardError) and exc.status_code in (400, 401, 403, 404, 422)
    if rejected and not run.had_saved_target:
        run.write_attempted = False
        if run.snapshot is not None:
            run.snapshot.pop("target", None)
            order.renewal_snapshot = json.dumps(run.snapshot)
    try:
        if not session.is_active:
            await session.rollback()
        await _release_renewal_claim(session, order, run)
    except Exception:
        logger.warning("renewal claim release failed order=%s", order.id, exc_info=True)
    return run.snapshot is not None and run.write_attempted


async def _hold_renewal_volume(
    session: AsyncSession, order: Order, service: UserService, plan: Plan, pg, run: _RenewalRun,
    *, data_limit: int | None,
) -> HeldVolume | None:
    """Hold the volume a renewal adds to what the customer has left."""
    if not order.reseller_id:
        return None
    new_limit = data_limit
    if run.snapshot is None and plan.pg_template_id:
        new_limit = await template_limit_if_gated(session, int(order.reseller_id), pg, int(plan.pg_template_id))
    elif new_limit is None:
        new_limit = 0
    try:
        return await hold_user_change(
            session, pg, int(service.pg_user_id), shop_id=int(order.reseller_id), new_limit=new_limit,
            # A template, and an old order that asks for it, may set the usage back to zero.
            resets_usage=run.snapshot is None, key=f"renew:{int(order.id)}", audience="customer",
        )
    except ProvisionError as e:
        raise ValueError(e.message) from e


def _sold_change(terms: dict) -> ServiceChange:
    """What the shop owes for: a whole period, or only the volume a change inside it adds."""
    if is_in_period(terms):
        previous, added = int(terms.get("previous_limit") or 0), terms.get("added_bytes")
        return ServiceChange(
            ChargeEvent.ADD_VOLUME, previous_limit_bytes=previous,
            data_limit_bytes=previous + int(added) if previous and added is not None else 0,
        )
    return ServiceChange(
        ChargeEvent.RENEW, data_limit_bytes=int(terms.get("volume_bytes") or 0),
        days=-(-int(terms.get("duration_seconds") or 0) // 86400),
    )


async def _charge_snapshot(
    session: AsyncSession, order: Order, service: UserService, change: ServiceChange
) -> ResellerCharge | None:
    return await charge_shop_change(
        session,
        shop_id=int(order.reseller_id),
        change=change,
        request_key=f"renew:{int(order.id)}",
        pg_username=str(service.pg_username or ""),
        panel_target={"order_id": int(order.id), "service_id": int(service.id)},
        created_by="renewal",
    )


async def _charge_renewal(
    session: AsyncSession, order: Order, service: UserService, plan: Plan, pg, run: _RenewalRun
) -> ResellerCharge | None:
    """Take the shop's PAYG charge for a renewal: what it sells, frozen on the order."""
    if not order.reseller_id or not await shop_charges_at_creation(session, int(order.reseller_id)):
        return None
    try:
        if run.snapshot is not None:
            return await _charge_snapshot(session, order, service, _sold_change(run.snapshot))
        if plan.pg_template_id:
            limit, days = await read_template_volume(pg, int(plan.pg_template_id))
        else:
            limit, days = plan_limit_bytes(plan), int(plan.duration_days or 0)
        change = ServiceChange(ChargeEvent.RENEW, data_limit_bytes=limit, days=days)
        return await _charge_snapshot(session, order, service, change)
    except ProvisionError as e:
        logger.warning("payg renewal charge refused order=%s: %s", order.id, e.message)
        raise ValueError(SHORTFALL_FOR_CUSTOMER) from e


@outside_web_read_budget
async def apply_renewal(
    session: AsyncSession, order: Order, service: UserService, plan: Plan,
    *, reset_traffic: bool = False,
) -> Order:
    from app.services.service_renewals import RenewalPendingReview

    snapshot_raw = getattr(order, "renewal_snapshot", None)
    snapshot = json.loads(snapshot_raw) if snapshot_raw else None
    if snapshot is not None:
        await _assert_renewal_matches_service(session, order, service)
    if not await _claim_renewal_order(session, order, service):
        return order

    had_saved_target = bool(snapshot and snapshot.get("target"))
    run = _RenewalRun(snapshot=snapshot, had_saved_target=had_saved_target, write_attempted=had_saved_target)
    volume_hold: HeldVolume | None = None
    payg_charge: ResellerCharge | None = None
    panel_touched = had_saved_target
    try:
        if is_plan_change(order.note) and not had_saved_target:
            from app.services.service_plan_change import assert_same_period  # imports this module

            await assert_same_period(session, service, snapshot or {})
        pg = await _renewal_panel_client(session, order, service)
        payload, data_limit, expire, gate_expire = await _renewal_targets(pg, service, plan, snapshot)
        await _assert_renewal_provision_gate(
            session, order, plan, run, data_limit=data_limit, gate_expire=gate_expire,
            hwid_limit=(payload or {}).get("hwid_limit"),
            to_on_hold=bool(payload and payload.get("status") == "on_hold"),
        )
        volume_hold = await _hold_renewal_volume(session, order, service, plan, pg, run, data_limit=data_limit)
        payg_charge = await _charge_renewal(session, order, service, plan, pg, run)
        panel_touched = True
        if snapshot is not None:
            pg_user = await _write_renewal_target(session, order, pg, service, run, payload)
        else:
            pg_user = await _write_legacy_renewal(pg, service, plan, data_limit=data_limit, expire=expire)
            if reset_traffic:
                await pg.reset_user_by_id(service.pg_user_id)
        _record_renewed_service(service, plan, pg_user, run, data_limit=data_limit, expire=expire)
        order.status = OrderStatus.DELIVERED.value
        order.service_mutation_pending = False
        await grant_volume_hold(session, volume_hold)
        await finish_charge(session, payg_charge, commit=False)
        await open_followup(session, FollowupKind.DELIVERY, int(order.id))
        await session.commit()
        await session.refresh(order)
        await _notify_renewal_delivered(session, order)
        return order
    except Exception as exc:
        pending_review = await _release_failed_renewal(session, order, run, exc)
        await settle_failed_hold(session, volume_hold, exc, panel_touched=panel_touched)
        await settle_failed_charge(session, payg_charge, exc, panel_touched=panel_touched)
        if pending_review:
            raise RenewalPendingReview() from exc
        raise
