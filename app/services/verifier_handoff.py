"""Hand a delegated receipt to staff when the verifier call never finished.

The receipt is saved before the external call and staff hear about it after the reply, so a restart or a
crash in between would leave it waiting with nobody told. ``claim_handoff`` decides who sends the review
card: the live call or this sweep, never both.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, OrderStatus, Payment, PaymentStatus
from app.services.db_safe import rollback_quiet
from app.services.receipt_verifier import not_handed_over
from app.services.receipts import review_by_staff

logger = logging.getLogger(__name__)

# Well past the verifier's own deadline, so a call that is still running is never overtaken.
HANDOFF_AFTER = timedelta(minutes=2)
BATCH_LIMIT = 50

BotOpener = Callable[[int | None], Awaitable[tuple[Bot | None, bool]]]


async def unfinished_reviews(session: AsyncSession, *, now: datetime | None = None) -> list[tuple[int, int | None]]:
    """Oldest-first payment ids, each with its order's shop, whose review staff were never asked for."""
    cutoff = (now or datetime.now(timezone.utc)) - HANDOFF_AFTER
    rows = await session.execute(
        select(Payment.id, Order.reseller_id)
        .join(Order, Order.id == Payment.order_id)
        .where(
            Payment.status == PaymentStatus.PENDING.value,
            Payment.verifier_destination.is_not(None),
            Payment.receipt_at <= cutoff,
            not_handed_over(),
            Order.status == OrderStatus.AWAITING_APPROVAL.value,
        )
        .order_by(Payment.receipt_at, Payment.id)
        .limit(BATCH_LIMIT)
    )
    return [(int(payment_id), int(shop_id) if shop_id else None) for payment_id, shop_id in rows.all()]


async def _hand_over(session: AsyncSession, payment_id: int, shop_id: int | None, open_bot: BotOpener) -> bool:
    payment = await session.get(Payment, payment_id, populate_existing=True)
    if payment is None:
        return False
    user = await session.get(BotUser, payment.user_id)
    bot, should_close = await open_bot(shop_id)
    if bot is None:
        logger.warning("verifier handoff: no bot for shop=%s payment=%s", shop_id, payment_id)
        return False
    try:
        return await review_by_staff(session, payment, bot=bot, user_tg_id=int(user.telegram_id) if user else None)
    finally:
        if should_close:
            await bot.session.close()


async def hand_over_unfinished(session: AsyncSession, *, open_bot: BotOpener, now: datetime | None = None) -> int:
    """One bounded pass; returns how many receipts were handed to staff. One failure never stops the rest."""
    handed = 0
    for payment_id, shop_id in await unfinished_reviews(session, now=now):
        try:
            handed += int(await _hand_over(session, payment_id, shop_id, open_bot))
        except Exception:
            logger.exception("verifier handoff failed payment=%s", payment_id)
            await rollback_quiet(session)
    return handed
