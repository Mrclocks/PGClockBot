"""The shop's rule for approving a card receipt without a person, at once or after a wait.

It belongs to the «تأیید خودکار رسید» switch. With the switch on and a wait set, a new service
purchase paid by card is approved after that wait and a renewal or add-on at once; with no wait,
every order receipt is approved at once. Both paths apply the same conditions: the amount cap,
the returning-customer rule, a known receipt fingerprint shared with no other payment, and a
customer who is not blocked. A wallet top-up receipt is never approved without a person.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import BotUser, Order, OrderStatus, Payment, PaymentMethod, PaymentReceiptFingerprint

SWITCH_KEY = "auto_approve_payments"
MINUTES_KEY = "auto_approve_after_minutes"
MAX_AMOUNT_KEY = "auto_approve_after_max_amount"
RETURNING_ONLY_KEY = "auto_approve_after_returning_only"
MAX_MINUTES = 24 * 60
MUTATION_NOTE_PREFIXES = ("renew:", "svc_addon:", "reseller_app:", "res_cap:", "res_pkg:")
TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


@dataclass(frozen=True, slots=True)
class ApprovalLimits:
    max_amount: int
    returning_only: bool


@dataclass(frozen=True, slots=True)
class ApprovalRule:
    minutes: int
    max_amount: int
    returning_only: bool

    @property
    def reason(self) -> str:
        return f"بدون بررسی ادمین تا {self.minutes} دقیقه"


def _whole_number(raw: object) -> int:
    text = str(raw or "").strip()
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 12 else 0


def limits_from_settings(settings: Mapping[str, str]) -> ApprovalLimits:
    """The amount cap (0 = none) and the returning-customer rule every automatic approval obeys."""
    return ApprovalLimits(
        max_amount=_whole_number(settings.get(MAX_AMOUNT_KEY)),
        returning_only=str(settings.get(RETURNING_ONLY_KEY, "1")).strip().lower() in TRUE_VALUES,
    )


def rule_from_settings(settings: Mapping[str, str]) -> ApprovalRule | None:
    """The shop's rule, or None while the switch is off or no wait is set (0, empty, malformed)."""
    if str(settings.get(SWITCH_KEY, "0")).strip().lower() not in TRUE_VALUES:
        return None
    minutes = _whole_number(settings.get(MINUTES_KEY))
    if minutes < 1:
        return None
    limits = limits_from_settings(settings)
    return ApprovalRule(
        minutes=min(minutes, MAX_MINUTES), max_amount=limits.max_amount, returning_only=limits.returning_only,
    )


def is_delayed_purchase(payment: Payment, order: Order | None) -> bool:
    """A card payment for a new service purchase: the kind the wait applies to."""
    if payment.is_wallet_topup or payment.method != PaymentMethod.CARD.value or order is None:
        return False
    note = order.note or ""
    return not note.startswith(MUTATION_NOTE_PREFIXES)


def returning_customer_clause(order: type[Order], shop_id: int | None) -> ColumnElement[bool]:
    """The order's customer already has another paid, delivered order in the same shop."""
    earlier = aliased(Order)
    return exists(
        select(earlier.id).where(
            earlier.user_id == order.user_id,
            earlier.id != order.id,
            earlier.status == OrderStatus.DELIVERED.value,
            earlier.amount > 0,
            earlier.reseller_id.is_(None) if shop_id is None else earlier.reseller_id == int(shop_id),
        )
    )


def unique_receipt_clause(payment: type[Payment]) -> ColumnElement[bool]:
    """The payment has a fingerprint and no other payment shares its file or image."""
    mine = aliased(PaymentReceiptFingerprint)
    other = aliased(PaymentReceiptFingerprint)
    has_one = exists(
        select(mine.id).where(
            mine.payment_id == payment.id,
            or_(mine.file_unique_id.is_not(None), mine.sha256.is_not(None)),
        )
    )
    shares = exists(
        select(other.id)
        .join(mine, mine.payment_id == payment.id)
        .where(
            other.payment_id != payment.id,
            or_(
                and_(mine.file_unique_id.is_not(None), other.file_unique_id == mine.file_unique_id),
                and_(mine.sha256.is_not(None), other.sha256 == mine.sha256),
            ),
        )
    )
    return and_(has_one, ~shares)


async def meets_approval_limits(
    session: AsyncSession, payment: Payment, *, shop_id: int | None, limits: ApprovalLimits,
) -> bool:
    """Whether an order receipt passes every condition of automatic approval; one query."""
    if payment.is_wallet_topup or payment.order_id is None:
        return False
    if limits.max_amount and int(payment.amount) > limits.max_amount:
        return False
    conditions = [Payment.id == int(payment.id), BotUser.is_blocked.is_(False), unique_receipt_clause(Payment)]
    if limits.returning_only:
        conditions.append(returning_customer_clause(Order, shop_id))
    found = await session.scalar(
        select(Payment.id)
        .join(Order, Order.id == Payment.order_id)
        .join(BotUser, BotUser.id == Payment.user_id)
        .where(*conditions)
    )
    return found is not None
