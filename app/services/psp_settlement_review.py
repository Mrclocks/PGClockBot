"""Gateway payments that were paid but cannot be applied go to the shop's staff.

A PSP gateway keeps the customer's money once the payment succeeds; verify only reads
it. When the paid amount differs, or the payment/order can no longer be approved (the
customer picked another method, the order was paid another way or cancelled), the
settlement is closed for review and the staff are told, instead of being re-verified
forever. The saved verify details let staff find the transaction for a refund.
"""

from __future__ import annotations

import html
import json
import logging
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, OrderStatus, Payment, PaymentSettlement, PaymentStatus, SettlementStatus
from app.services.payment_providers.base import VerifyResult

logger = logging.getLogger(__name__)

REVIEW_PREFIX = "review:"
REVIEW_IN_PROGRESS_MESSAGE = "این پرداخت در حال بررسی است؛ با پشتیبانی در تماس باشید"
REVIEW_NOTICE_TITLE = "⚠️ پرداخت درگاه آنلاین نیاز به بررسی دارد"

REVIEW_REASONS = {
    "atlas_manual": "اطلس‌پی تحویل خودکار را تأیید نکرد. مبلغ واقعی واریز و کسری احتمالی را بررسی کنید.",
    "payment_not_pending": (
        "مبلغ در درگاه پرداخت شده ولی این پرداخت در ربات دیگر باز نیست "
        "(روش پرداخت عوض شده یا سفارش لغو شده). خودکار اعمال نشد؛ "
        "تحویل دستی یا استرداد وجه لازم است."
    ),
    "order_closed": (
        "مبلغ در درگاه پرداخت شده ولی سفارش قبلاً پرداخت، تحویل یا لغو شده است. "
        "خودکار اعمال نشد؛ احتمالاً پرداخت تکراری است و استرداد وجه لازم است."
    ),
    "amount_mismatch": "مبلغ پرداخت‌شده در درگاه با مبلغ این پرداخت یکی نیست. خودکار اعمال نشد.",
    "invoice_mismatch": "شناسهٔ فاکتورِ تراکنش پرداخت‌شده با این پرداخت یکی نیست. خودکار اعمال نشد.",
    "partially_paid": (
        "مشتری کمتر از مبلغ فاکتور پرداخت کرده و درگاه پرداخت را ناقص بسته است. "
        "خودکار اعمال نشد؛ مبلغ دریافتی را در پنل درگاه ببینید و دستی تصمیم بگیرید."
    ),
    "gateway_missing": (
        "درگاه این پرداخت در تنظیمات فروشگاه حذف یا تغییر داده شده است. "
        "امکان استعلام خودکار وجود ندارد؛ وضعیت واریز را در پنل درگاه بررسی کنید."
    ),
    "poll_error_expired": (
        "استعلام خودکار این پرداخت به‌دلیل خطای مداوم ارتباط با درگاه پیش از پایان مهلت ۴۸ ساعته ناموفق ماند. "
        "وضعیت واریز را در پنل درگاه بررسی کنید."
    ),
}

# Orders approve_payment can still move to PAID.
_APPROVABLE_ORDER_STATUSES = frozenset(
    {
        OrderStatus.PENDING.value,
        OrderStatus.AWAITING_RECEIPT.value,
        OrderStatus.AWAITING_APPROVAL.value,
    }
)
# Not SETTLING: that claim belongs to the path approving the payment, which decides its outcome.
_REVIEWABLE_STATUSES = (
    SettlementStatus.CREATED.value,
    SettlementStatus.AWAITING.value,
)


def is_in_review(settlement: PaymentSettlement) -> bool:
    return settlement.status == SettlementStatus.FAILED.value and str(
        settlement.error_message or ""
    ).startswith(REVIEW_PREFIX)


async def unusable_payment_reason(session: AsyncSession, payment: Payment) -> str | None:
    """Why a verified gateway payment cannot be approved, or None when it can.

    Both statuses are read now, in one statement: the caller's ``payment`` was loaded before
    the gateway call, and a parallel return, poll or check may have approved it meanwhile.
    Separate reads could see the order already paid and the payment still pending.
    """
    row = (
        await session.execute(
            select(Payment.status, Payment.is_wallet_topup, Order.status)
            .outerjoin(Order, Order.id == Payment.order_id)
            .where(Payment.id == int(payment.id))
        )
    ).one_or_none()
    if row is None:
        return "payment_not_pending"
    payment_status, is_wallet_topup, order_status = row
    if payment_status == PaymentStatus.APPROVED.value:
        return None
    if payment_status != PaymentStatus.PENDING.value:
        return "payment_not_pending"
    if is_wallet_topup or order_status is None:
        return None
    if order_status not in _APPROVABLE_ORDER_STATUSES:
        return "order_closed"
    return None


def merge_verify_details(provider_payload: str | None, verified: VerifyResult) -> str:
    """Add what the gateway reported (never the raw response) to the saved payload."""
    try:
        data: Any = json.loads(provider_payload or "{}")
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    data["verify"] = {
        "reference": verified.reference,
        "paid_at": verified.paid_at,
        "amount": verified.amount,
    }
    return json.dumps(data, ensure_ascii=False)[:4000]


async def send_to_review(
    session: AsyncSession,
    settlement: PaymentSettlement,
    reason: str,
    *,
    verified: VerifyResult,
) -> None:
    """Close the settlement for staff review once; only the caller that closes it notifies."""
    claimed = await session.execute(
        update(PaymentSettlement)
        .where(
            PaymentSettlement.id == int(settlement.id),
            PaymentSettlement.status.in_(_REVIEWABLE_STATUSES),
        )
        .values(
            status=SettlementStatus.FAILED.value,
            error_message=f"{REVIEW_PREFIX}{reason}",
            provider_payload=merge_verify_details(settlement.provider_payload, verified),
            checkout_token=None,
        )
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    await session.refresh(settlement)
    if claimed.rowcount == 1:
        logger.warning(
            "psp settlement sent to review settlement=%s reason=%s", settlement.id, reason
        )
        await _notify_staff(session, settlement, reason, verified=verified)
        await _notify_customer_review(session, settlement)


async def _notify_customer_review(session: AsyncSession, settlement: PaymentSettlement) -> None:
    """Tell the payer their payment needs manual review instead of leaving them in silence."""
    # Local imports: payer_notify and support_button pull in bot modules.
    from app.services.payer_notify import notify_payer
    from app.services.support_button import support_markup

    payment = await session.get(Payment, int(settlement.payment_id))
    if payment is None or not payment.user_id:
        return
    await notify_payer(
        session,
        int(payment.user_id),
        title="⏳ پرداخت در حال بررسی است",
        body=REVIEW_IN_PROGRESS_MESSAGE,
        shop_id=settlement.shop_owner_id,
        reply_markup=support_markup(),
    )


async def _notify_staff(
    session: AsyncSession, settlement: PaymentSettlement, reason: str, *, verified: VerifyResult
) -> None:
    # Local import: notifications pulls in bot keyboards, which import payment modules.
    from app.services.notifications import notify_settlement_review

    payment = await session.get(Payment, int(settlement.payment_id))
    if payment is None:
        return
    detail = REVIEW_REASONS.get(reason, reason)
    if verified.reference:
        detail = f"{detail}\nکد رهگیری درگاه: {html.escape(verified.reference)}"
    if verified.amount is not None and int(verified.amount) != int(payment.amount):
        detail = f"{detail}\nمبلغ پرداخت‌شده: {int(verified.amount)}"
    try:
        await notify_settlement_review(
            session,
            payment,
            shop_id=settlement.shop_owner_id,
            reason=detail,
            title=REVIEW_NOTICE_TITLE,
        )
    except Exception:
        # The review marker is saved; staff still see it on the settlement.
        logger.warning("psp review notice failed settlement=%s", settlement.id, exc_info=True)
