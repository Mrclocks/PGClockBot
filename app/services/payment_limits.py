"""Per-customer caps on unpaid wallet top-ups and on receipts waiting for review.

They keep one customer from filling a shop's open payments or its review queue.
Every count is scoped to one purse (``shop_id``; None is the platform), and the
customer's ``bot_users`` row is locked for the rest of the transaction, so two
taps at once cannot both pass the check. Callers commit right after the write the check
guards and make no network call in between.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, Payment, PaymentStatus
from app.services.shop_scope import pending_receipt_clause

# Unpaid top-ups without a receipt a customer may hold at once (stale ones expire).
OPEN_TOPUP_LIMIT = 3
OPEN_TOPUP_WINDOW = timedelta(days=1)
# Receipts of one customer that the staff of one purse have not decided yet.
PENDING_REVIEW_LIMIT = 3

OPEN_TOPUP_LIMIT_TEXT = "چند شارژ پرداخت‌نشده دارید؛ ابتدا رسید یکی را بفرستید یا کمی بعد دوباره تلاش کنید"
PENDING_REVIEW_LIMIT_TEXT = (
    "چند رسید شما هنوز در انتظار بررسی است؛ پس از بررسی آن‌ها رسید این پرداخت را دوباره بفرستید."
)
ONE_REVIEW_TEXT = "رسید قبلی شما هنوز در انتظار بررسی است؛ پس از بررسی آن، رسید این پرداخت را دوباره بفرستید."


class PaymentLimitError(ValueError):
    """A per-customer payment cap was reached (Persian, safe to show)."""


async def _lock_customer(session: AsyncSession, user_id: int) -> None:
    await session.execute(select(BotUser.id).where(BotUser.id == int(user_id)).with_for_update())


def _topup_purse(shop_id: int | None):
    return Payment.wallet_shop_id.is_(None) if shop_id is None else Payment.wallet_shop_id == int(shop_id)


async def assert_open_topup_room(
    session: AsyncSession, *, user_id: int, shop_id: int | None, now: datetime | None = None
) -> None:
    """Refuse a new top-up while the customer holds ``OPEN_TOPUP_LIMIT`` unpaid ones in this purse."""
    await _lock_customer(session, user_id)
    since = (now or datetime.now(timezone.utc)) - OPEN_TOPUP_WINDOW
    open_count = await session.scalar(
        select(func.count())
        .select_from(Payment)
        .where(
            Payment.user_id == int(user_id),
            Payment.is_wallet_topup.is_(True),
            _topup_purse(shop_id),
            Payment.status == PaymentStatus.PENDING.value,
            Payment.receipt_file_id.is_(None),
            Payment.created_at >= since,
        )
    )
    if int(open_count or 0) >= OPEN_TOPUP_LIMIT:
        raise PaymentLimitError(OPEN_TOPUP_LIMIT_TEXT)


async def assert_review_room(
    session: AsyncSession, *, user_id: int, shop_id: int | None, payment_id: int, limit: int = PENDING_REVIEW_LIMIT
) -> None:
    """Refuse a receipt that would open a new review while ``limit`` others wait.

    Only photos the customer sent count: gateway and settlement records keep a
    ``channel:reference`` marker in ``receipt_file_id``, and a Telegram file id never
    contains a colon. ``payment_id`` itself is left out, so a second look at the same
    payment is never refused.
    """
    await _lock_customer(session, user_id)
    waiting = await session.scalar(
        select(func.count())
        .select_from(Payment)
        .outerjoin(Order, Order.id == Payment.order_id)
        .where(
            Payment.user_id == int(user_id),
            Payment.id != int(payment_id),
            pending_receipt_clause(shop_id),
            ~Payment.receipt_file_id.contains(":"),
        )
    )
    if int(waiting or 0) >= limit:
        raise PaymentLimitError(PENDING_REVIEW_LIMIT_TEXT if limit > 1 else ONE_REVIEW_TEXT)
