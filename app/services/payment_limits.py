"""Per-customer cap on unpaid wallet top-ups.

It keeps one customer from filling a shop's list of open payments. The count is
scoped to one purse (``shop_id``; None is the platform), and the customer's
``bot_users`` row is locked for the rest of the transaction, so two taps at once
cannot both pass the check. Callers commit right after the write the check
guards and make no network call in between.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Payment, PaymentStatus

# Unpaid top-ups without a receipt a customer may hold at once (stale ones expire).
OPEN_TOPUP_LIMIT = 3
OPEN_TOPUP_WINDOW = timedelta(days=1)
OPEN_TOPUP_LIMIT_TEXT = "چند شارژ پرداخت‌نشده دارید؛ ابتدا رسید یکی را بفرستید یا کمی بعد دوباره تلاش کنید"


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
