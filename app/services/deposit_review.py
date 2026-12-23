"""Judge the deposit of a receipt that waits for review: what it matches, and what staff read off it.

The approval itself stays in ``orders.approve_payment``; this module prepares it and carries the decision of an
authorized person to accept a deposit that was used before.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import DepositRecord, Order, Payment, PaymentStatus
from app.services.authz import authz_from_staff, can_shop
from app.services.db_safe import rollback_quiet
from app.services.deposit_ledger import (
    OVERRIDE_PERMISSION,
    DepositError,
    DepositReuse,
    evidence_of_payment,
    has_photo_receipt,
    shop_rules,
)
from app.services.deposit_matching import (
    ROW_ID_MAX,
    SOURCE_BOT,
    STATUS_REVIEW,
    DepositEvidence,
    DepositMatch,
    find_matches,
)
from app.services.receipt_texts import is_unusual_text, text_warnings
from app.services.shop_manual_adjust import parse_reason
from app.services.shop_scope import payment_shop_id
from app.services.staff_audit import StaffActor

logger = logging.getLogger(__name__)

PAYMENT_NOT_FOUND = "این پرداخت پیدا نشد"
NOT_WAITING = "این پرداخت دیگر در انتظار بررسی نیست"
REUSE_DENIED = "برای پذیرفتن واریز تکراری دسترسی «پذیرفتن یا آزاد کردن واریز تکراری» لازم است"
NOTE_LINES = 3


@dataclass(frozen=True, slots=True)
class DepositReview:
    """Everything a person needs to decide one waiting receipt."""

    payment: Payment
    evidence: DepositEvidence
    matches: list[DepositMatch]
    needs_tracking: bool
    # What staff should check in the customer's texts, as plain text.
    text_warnings: list[str] = field(default_factory=list)

    @property
    def is_waiting(self) -> bool:
        return self.payment.status == PaymentStatus.PENDING.value

    @property
    def is_used(self) -> bool:
        return any(match.is_certain for match in self.matches)


async def _shop_payment(session: AsyncSession, shop_id: int | None, payment_id: int) -> Payment:
    """The card payment, when it belongs to this shop."""
    if not 0 < int(payment_id) <= ROW_ID_MAX:
        raise DepositError(PAYMENT_NOT_FOUND)
    payment = await session.get(Payment, int(payment_id), populate_existing=True)
    if payment is None or not has_photo_receipt(payment):
        raise DepositError(PAYMENT_NOT_FOUND)
    order = await session.get(Order, int(payment.order_id)) if payment.order_id else None
    if (payment_shop_id(payment, order) or None) != (shop_id or None):
        raise DepositError(PAYMENT_NOT_FOUND)
    return payment


async def load_review(session: AsyncSession, shop_id: int | None, payment_id: int) -> DepositReview:
    payment = await _shop_payment(session, shop_id, payment_id)
    evidence = await evidence_of_payment(session, payment)
    rules = await shop_rules(session, shop_id)
    matches = await find_matches(
        session, shop_id, evidence, payment_id=int(payment.id), similar=rules.warns_similar
    )
    return DepositReview(
        payment, evidence, matches, rules.needs_tracking and not evidence.tracking_number,
        await text_warnings(session, payment, shop_id),
    )


async def save_facts(
    session: AsyncSession, shop_id: int | None, payment_id: int, facts: DepositEvidence, *, actor: StaffActor
) -> None:
    """Keep what staff read off a waiting receipt (number, card, date) until it is decided. The caller commits."""
    payment = await _shop_payment(session, shop_id, payment_id)
    if payment.status != PaymentStatus.PENDING.value:
        raise DepositError(NOT_WAITING)
    values = {
        "tracking_number": facts.tracking_number, "card_last4": facts.card_last4, "paid_on": facts.paid_on,
        "actor": actor.label[:128],
    }
    saved = await session.scalar(
        insert(DepositRecord)
        .values(
            shop_id=shop_id, source=SOURCE_BOT, status=STATUS_REVIEW, amount=int(payment.amount), method=payment.method,
            payment_id=int(payment.id), payment_ref=int(payment.id), order_ref=payment.order_id, **values,
        )
        # A reviewer who approves at this moment already wrote the row; its facts are final.
        .on_conflict_do_update(
            index_elements=["payment_id"], index_where=DepositRecord.payment_id.is_not(None), set_=values,
            where=DepositRecord.status == STATUS_REVIEW,
        )
        .returning(DepositRecord.id)
    )
    if saved is None:
        raise DepositError(NOT_WAITING)


async def allow_reuse(
    session: AsyncSession, staff: dict, shop_id: int | None, payment_id: int, *, reason: object, actor: StaffActor
) -> DepositReuse:
    """The decision to approve a used deposit anyway: checks the permission and the reason.

    The approval that uses the decision writes it to the staff log, so a refused approval leaves no trace of it.
    """
    if not can_shop(authz_from_staff(staff), OVERRIDE_PERMISSION):
        raise DepositError(REUSE_DENIED)
    payment = await _shop_payment(session, shop_id, payment_id)
    if payment.status != PaymentStatus.PENDING.value:
        raise DepositError(NOT_WAITING)
    return DepositReuse(note=parse_reason(reason), by=actor)


def matches_note(matches: list[DepositMatch]) -> str | None:
    """The warning lines on the reviewer's card; None when nothing was found."""
    if not matches:
        return None
    lines = [f"• {match.label}: {match.where}" for match in matches[:NOTE_LINES]]
    head = "⛔ این واریز قبلاً مصرف شده:" if any(match.is_certain for match in matches) else "⚠️ این واریز را دقیق‌تر ببینید:"
    return "\n".join([head, *lines])


async def matches_of_receipt(session: AsyncSession, payment: Payment, shop_id: int | None) -> list[DepositMatch] | None:
    """Earlier uses of a receipt that just arrived; None when the check failed.

    A receipt is never lost because of this check: the approval looks again, under the lock.
    """
    try:
        rules = await shop_rules(session, shop_id)
        return await find_matches(
            session, shop_id, await evidence_of_payment(session, payment), payment_id=int(payment.id),
            similar=rules.warns_similar,
        )
    except SQLAlchemyError:
        logger.warning("deposit check failed payment=%s", payment.id, exc_info=True)
        await rollback_quiet(session)
        await session.refresh(payment)
        return None


async def needs_person(session: AsyncSession, payment: Payment, shop_id: int | None) -> bool:
    """Whether automatic approval must leave this receipt to a person because of its deposit or its text."""
    if (await shop_rules(session, shop_id)).needs_tracking or await is_unusual_text(session, payment, shop_id):
        return True
    matches = await matches_of_receipt(session, payment, shop_id)
    return matches is None or bool(matches)

