"""Volume a PAYG representative buys for its sub-representative, paid in full when it is given.

A PAYG representative has no package to split. The gigabytes it passes on are sold to it at its own
price per gigabyte, taken from its wallet in the same transaction that writes the share, so neither
can exist without the other and a repeated tap finds nothing left to buy. The sub-representative's
own sales are not charged again. Paid volume is not taken back and not refunded; only a creation the
panel definitely refused returns its money, because the volume never existed.

Only packages priced by traffic alone can do this: with a price per user, users made below the
sub-representative would cost nothing.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerCharge, ResellerPlan, ResellerProfile
from app.services.billing import (
    GB,
    WalletShortfall,
    is_payg,
    payg_spendable_for_charges,
    usage_price_per_gb,
)
from app.services.credit_statements import LadderStep, shop_restriction
from app.services.formatting import format_number, format_toman
from app.services.numbers import to_fa_digits
from app.services.payg_charges import ChargeRequest, ChargeStatus, new_request_key, refund_charge, settle_charge, take_charge
from app.services.payg_pricing import (
    BASIS_TRAFFIC,
    MAX_PRICE,
    ChargeEvent,
    ChargeQuote,
    PaygPriceError,
    ServiceChange,
    child_plan_id_of,
    rates_from_plan,
)
from app.services.representative_shares import Share, ShareError
from app.services.shop_payg_prices import shop_prices

logger = logging.getLogger(__name__)

NO_PRICE = "پلن شما قیمت جدا برای هر گیگ ندارد یا هر کاربر را هم حساب می‌کند؛ افزایش حجم زیرمجموعه با آن ممکن نیست"
ONLY_MORE = "پول این حجم پرداخت شده و برگشت ندارد؛ حجم زیرمجموعه را فقط می‌شود بیشتر کرد"
OVERDUE = "به دلیل بدهی سررسیدگذشته خرید حجم برای زیرمجموعه بسته است؛ صورت‌حساب را پرداخت کنید"
TOO_MUCH = "مبلغ این حجم بیش از حد مجاز است؛ حجم را کمتر کنید"
REFUND_NOTE = "پاسارگارد ساخت زیرمجموعه را نپذیرفت"


@dataclass(frozen=True, slots=True)
class Purchase:
    """What the person confirmed: the shown amount, and whether the platform owner acts."""

    expected_amount: int | None = None
    by_owner: bool = False


@dataclass(frozen=True, slots=True)
class PrepaidOffer:
    """What the forms show before anything is paid."""

    price_per_gb: int
    # The wallet, with the credit line it may still use.
    spendable: int
    # Gigabytes of this sub-representative that cost nothing more.
    paid_gb: int = 0

    @property
    def affordable_gb(self) -> int:
        return max(0, self.spendable) // self.price_per_gb if self.price_per_gb else 0

    def amount_for(self, gb: int) -> int:
        return max(0, int(gb) - self.paid_gb) * self.price_per_gb


async def price_for_children(session: AsyncSession, profile: ResellerProfile) -> int:
    """Toman per gigabyte this PAYG representative pays for passed-on volume; 0 when it cannot buy any."""
    if not is_payg(profile) or child_plan_id_of(profile) is not None:
        return 0
    plan = await session.get(ResellerPlan, int(profile.plan_id)) if profile.plan_id else None
    if plan is not None:
        try:
            rates = rates_from_plan(plan)
        except PaygPriceError:
            logger.warning("unreadable PAYG price plan=%s", plan.id, exc_info=True)
            return 0
        if rates.basis != BASIS_TRAFFIC:
            return 0
        if rates.charge_upfront:
            return (await shop_prices(session, int(profile.user_id))).over(rates).price_per_gb
    return await usage_price_per_gb(session, profile)


async def paid_gb_of(
    session: AsyncSession, child: ResellerProfile, current: Share, *, used_gb: int, sold_bytes: int
) -> int:
    """Volume a sub-representative already has, so buying more never charges it again.

    One from before shares existed keeps what it had. While it was billed per use, only what it used
    or what a charge at sale really paid for counts: sold but unpaid volume would otherwise be free.
    ``sold_bytes`` is what it used and what its customers may still use.
    """
    if not is_payg(child):
        return current.gb or used_gb
    paid = select(func.coalesce(func.sum(ResellerCharge.bytes_charged * ResellerCharge.quantity), 0)).where(
        ResellerCharge.shop_id == int(child.user_id), ResellerCharge.status != str(ChargeStatus.REFUNDED)
    )
    if child_plan_id_of(child) is not None:
        # Its own charge went to its parent; the parent's half is what paid for the volume.
        paid = paid.where(ResellerCharge.linked_charge_id.is_not(None))
    return max(used_gb, min(sold_bytes, int(await session.scalar(paid) or 0)) // int(GB))


def _quote(price_per_gb: int, gb: int) -> ChargeQuote:
    amount = price_per_gb * gb
    if amount > MAX_PRICE:
        raise ShareError(TOO_MUCH)
    return ChargeQuote(
        amount=amount, bytes_charged=gb * int(GB), days_charged=0, user_units=0, is_unlimited=False,
        price_per_gb=price_per_gb, user_price=0,
    )


def _assert_amount_was_shown(purchase: Purchase, amount: int) -> None:
    if purchase.expected_amount != amount:
        raise ShareError(to_fa_digits(
            f"هزینهٔ این حجم الان {format_toman(amount)} است و با مبلغی که دیدید فرق دارد؛ "
            "فرم را دوباره باز کنید و مبلغ تازه را تأیید کنید"
        ))


async def _share_quote(
    session: AsyncSession, parent: ResellerProfile, *, gb: int, paid_gb: int, by_owner: bool = False
) -> ChargeQuote | None:
    """What the unpaid part of ``gb`` costs this parent now, or why it may not buy; None when nothing is charged."""
    if not is_payg(parent):
        return None
    price = await price_for_children(session, parent)
    if not price and by_owner:
        return None  # The platform owner gives its own volume, as before.
    if gb < paid_gb:
        raise ShareError(ONLY_MORE)
    if gb == paid_gb:
        return None
    if not price:
        raise ShareError(NO_PRICE)
    if await shop_restriction(session, int(parent.user_id)) >= LadderStep.NO_CREATE:
        raise ShareError(OVERDUE)
    return _quote(price, gb - paid_gb)


async def share_cost(
    session: AsyncSession, parent: ResellerProfile, *, gb: int, paid_gb: int = 0, waiting_gb: int = 0
) -> int:
    """What the parent will be charged for this share; ``ShareError`` when it cannot pay it.

    ``waiting_gb`` is volume other requests will buy from the same wallet before it.
    """
    quote = await _share_quote(session, parent, gb=gb, paid_gb=paid_gb)
    if quote is None:
        return 0
    spendable = await payg_spendable_for_charges(session, parent)
    if quote.amount + waiting_gb * int(quote.price_per_gb) > spendable:
        raise ShareError(to_fa_digits(
            f"اعتبار کیف پول کافی نیست: هزینهٔ این حجم {format_toman(quote.amount)} است"
        ))
    return int(quote.amount)


async def buy_share(
    session: AsyncSession, parent: ResellerProfile, child_admin: str, *, gb: int, paid_gb: int, purchase: Purchase,
    request_key: str = "",
) -> ResellerCharge | None:
    """Charge the PAYG parent for the part of ``gb`` it has not paid yet; the caller commits it with the share.

    The caller holds the parent's profile lock. None when nothing is charged. Without ``request_key``
    the charge is final at once: the share is then in the database and the panel only follows it.
    """
    quote = await _share_quote(session, parent, gb=gb, paid_gb=paid_gb, by_owner=purchase.by_owner)
    if quote is None:
        return None
    _assert_amount_was_shown(purchase, quote.amount)
    request = ChargeRequest(
        request_key=request_key or f"share:{new_request_key()}",
        change=ServiceChange(ChargeEvent.CHILD_SHARE, data_limit_bytes=gb * int(GB), previous_limit_bytes=paid_gb * int(GB)),
        pg_username=child_admin, panel_target={"pg_username": child_admin, "gb": gb},
        created_by="owner" if purchase.by_owner else "representative",
    )
    spendable = await payg_spendable_for_charges(session, parent)
    try:
        charge = await take_charge(session, parent, request, quote, note=f"حجم زیرمجموعه {child_admin}: {gb - paid_gb} گیگ")
    except WalletShortfall as exc:
        raise ShareError(to_fa_digits(
            f"اعتبار کیف پول کافی نیست: {format_number(gb - paid_gb)} گیگ {format_toman(quote.amount)} می‌شود و "
            f"موجودی قابل خرج {format_toman(max(0, spendable))} است"
        )) from exc
    if not request_key:
        await settle_charge(session, charge, commit=False)
    return charge


async def _open_charge(session: AsyncSession, parent_admin: str, request_key: str) -> ResellerCharge | None:
    return await session.scalar(
        select(ResellerCharge)
        .join(ResellerProfile, ResellerProfile.user_id == ResellerCharge.shop_id)
        .where(
            ResellerProfile.pg_admin_username == parent_admin, ResellerCharge.request_key == request_key,
            ResellerCharge.status.in_([str(ChargeStatus.PENDING), str(ChargeStatus.REVIEW)]),
        )
        .order_by(ResellerCharge.attempt.desc()).limit(1)
    )


async def settle_creation(session: AsyncSession, parent_admin: str, request_key: str, *, created: bool) -> None:
    """Close the charge of a creation in the caller's transaction: final, or returned when nothing was made."""
    charge = await _open_charge(session, parent_admin, request_key)
    if charge is None:
        return
    if created:
        await settle_charge(session, charge, commit=False)
    else:
        await refund_charge(session, charge, reason=REFUND_NOTE, commit=False)


async def alert_parent_credit(session: AsyncSession, parent_shop_id: int) -> None:
    """After a committed purchase: tell the representative how much of its credit line is used."""
    # Deferred: the gate reaches the family modules through the volume gate.
    from app.services.payg_gate import alert_credit_use, shop_profile

    profile = await shop_profile(session, parent_shop_id)
    if profile is not None and is_payg(profile):
        await alert_credit_use(session, profile)
