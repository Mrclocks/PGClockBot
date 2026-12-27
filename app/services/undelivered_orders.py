"""What happens to a paid order whose delivery failed: record it, alert staff, tell the buyer.

Every path that approves a payment or starts a delivery ends here on failure, so the outcome is the
same wherever the decision was made. A delivery that created nothing is queued for the retry job. One
the panel may have carried out is held for staff: a second create would give the buyer two accounts.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

from aiogram import Bot
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, OrderStatus, Payment, PaymentStatus
from app.services.db_safe import rollback_quiet
from app.services.delivery import send_delivery_to_user
from app.services.delivery_failures import note_delivery_send_failure
from app.services.delivery_recovery_policy import buyer_can_expect_auto_retry, payment_outcome_unknown
from app.services.orders import DeliveryAttempt, hold_unknown_delivery_for_review
from app.services.pasarguard import failure_text
from app.services.redact import redact, user_safe_error
from app.services.reseller_bots import open_notify_bot_for_user, open_platform_notify_bot

logger = logging.getLogger(__name__)
T = TypeVar("T")

FAILURE_DETAIL_LIMIT = 300
REASON_LIMIT = 160

APPROVED_UNDELIVERED = "پرداخت تأیید شد ولی سرویس تحویل نشد"
HINT_AUTO = "ربات خودکار دوباره تلاش می‌کند؛ سفارش در «تحویل ناموفق» است."
HINT_STAFF = "سفارش در «تحویل ناموفق» منتظر تصمیم شماست."
HINT_UNKNOWN = "شاید سرویس در پنل ساخته شده باشد؛ اول پنل را ببینید و بعد از «تحویل ناموفق» تصمیم بگیرید."
OUTCOME_UNKNOWN_REFUSAL = f"نتیجهٔ تحویل قبلی این سفارش نامعلوم است. {HINT_UNKNOWN}"


class UndeliveredOrder(ValueError):
    """The payment stands, but the order was not delivered; the failure is already recorded."""


def assert_outcome_known(payment: Payment | None) -> None:
    """Refuse to deliver again from a general approve action what the panel may already hold."""
    if payment_outcome_unknown(payment):
        raise ValueError(OUTCOME_UNKNOWN_REFUSAL)


async def record_undelivered(
    session: AsyncSession, *, order: Order | None, payment: Payment, error: str, outcome_unknown: bool
) -> None:
    """List the order under failed deliveries; an unknown outcome is stamped so nothing repeats it."""
    if outcome_unknown and order is not None:
        await hold_unknown_delivery_for_review(session, order, error=error)
        await session.refresh(payment)
        return
    await note_delivery_send_failure(session, order=order, payment=payment, error=error)


async def alert_undelivered(
    session: AsyncSession, *, payment: Payment, order: Order | None, error: str, bot: Bot | None = None
) -> None:
    """Best-effort messages to the order's staff and its buyer; ``bot`` None opens the right ones."""
    buyer = await session.get(BotUser, int(payment.user_id)) if payment.user_id else None
    buyer_tg = buyer.telegram_id if buyer is not None else None
    await _alert_staff(session, payment, buyer_tg, error=error, bot=bot)
    if buyer_tg is not None and order is not None:
        await _alert_buyer(session, buyer, payment, order, bot=bot)


async def _alert_staff(
    session: AsyncSession, payment: Payment, buyer_tg: int | None, *, error: str, bot: Bot | None
) -> None:
    # Local import: notifications imports handler code that imports this module.
    from app.services.notifications import notify_approved_delivery_stuck

    payment_id = int(payment.id)
    sender = bot or open_platform_notify_bot()
    try:
        await notify_approved_delivery_stuck(sender, session, payment, buyer_tg, error=error)
    except Exception:
        # The failed-delivery list still shows the order to staff.
        logger.warning("undelivered staff notice failed payment=%s", payment_id, exc_info=True)
    finally:
        if bot is None:
            await sender.session.close()


async def _alert_buyer(
    session: AsyncSession, buyer: BotUser, payment: Payment, order: Order, *, bot: Bot | None
) -> None:
    payment_id = int(payment.id)
    try:
        sender, should_close = (bot, False) if bot is not None else await open_notify_bot_for_user(
            session, buyer, shop_id=order.reseller_id
        )
        try:
            await send_delivery_to_user(sender, int(buyer.telegram_id), session, payment, order)
        finally:
            if should_close:
                await sender.session.close()
    except Exception:
        logger.warning("undelivered buyer notice failed payment=%s", payment_id, exc_info=True)


async def approved_payment_of(session: AsyncSession, order_id: int) -> Payment | None:
    return await session.scalar(
        select(Payment)
        .where(Payment.order_id == order_id, Payment.status == PaymentStatus.APPROVED.value)
        .order_by(Payment.id.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )


async def _approved_undelivered(session: AsyncSession, order_id: int) -> tuple[Order, Payment] | None:
    """The order and its approved payment when the money stands and no delivery is under way."""
    order = await session.get(Order, order_id, populate_existing=True)
    if order is None or order.status != OrderStatus.PAID.value:
        return None
    payment = await approved_payment_of(session, order_id)
    return (order, payment) if payment is not None else None


def undelivered_text(order: Order, payment: Payment, exc: Exception) -> str:
    """What the person who approved is told: the reason and what happens next."""
    reason = user_safe_error(exc, fallback="", limit=REASON_LIMIT)
    head = f"{APPROVED_UNDELIVERED}: {reason}" if reason else APPROVED_UNDELIVERED
    if payment_outcome_unknown(payment):
        hint = HINT_UNKNOWN
    else:
        hint = HINT_AUTO if buyer_can_expect_auto_retry(order, payment) else HINT_STAFF
    return f"{head.rstrip('.')}. {hint}"


async def deliver_or_report(
    session: AsyncSession,
    order_id: int | None,
    deliver: Callable[[DeliveryAttempt], Awaitable[T]],
    *,
    bot: Bot | None = None,
) -> T:
    """Run a staff approval or delivery; a paid order it leaves undelivered is recorded and reported.

    Raises ``UndeliveredOrder`` then. Any other failure (nothing was approved, or another request is
    delivering the order) is raised unchanged. After a failure the session is rolled back, so callers
    reload the rows they go on using.
    """
    attempt = DeliveryAttempt()
    try:
        return await deliver(attempt)
    except Exception as exc:
        await rollback_quiet(session)
        stuck = await _approved_undelivered(session, order_id) if order_id is not None else None
        if stuck is None:
            raise
        order, payment = stuck
        error = redact(failure_text(exc), limit=FAILURE_DETAIL_LIMIT)
        logger.warning("approved order left undelivered order=%s: %s", order_id, error)
        await record_undelivered(
            session, order=order, payment=payment, error=error, outcome_unknown=attempt.panel_may_hold_account
        )
        text = undelivered_text(order, payment, exc)
        await alert_undelivered(session, payment=payment, order=order, error=error, bot=bot)
        raise UndeliveredOrder(text) from exc
