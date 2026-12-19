"""Clear the receipt review queue in one go: reject the receipts older than a chosen age.

Staff who fall behind on reviews end up with a badge they cannot empty one receipt at a time.
A clear rejects, it never deletes: each receipt goes through ``reject_payment``, so its order is
rejected, discount codes, trials and custom plans are released, the decision is written to the
staff log, and the receipt fingerprint stays for duplicate detection. Permanent deletion stays
with ``order_purge``.

Only receipts in the shop's own queue are touched (``operator_queues.receipt_queue_clause``), and
never one whose money may still move (an open gateway checkout or a void in progress). Each
receipt is one unit of work: its row is locked and re-checked against the same rules, rejected
through the atomic status claim, and committed alone together with its customer notice, so two
staff clearing at the same moment never reject or notify twice. Review cards in staff chats are
updated after the rows are committed, never inside a transaction.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, Payment
from app.services.customer_notice_queue import add_notice
from app.services.db_safe import rollback_quiet
from app.services.operator_queues import receipt_queue_clause
from app.services.order_purge import money_may_still_move
from app.services.orders import reject_payment
from app.services.payment_review_messages import sync_review_messages
from app.services.receipt_clear_texts import REJECTED_ACTION

logger = logging.getLogger(__name__)

# Age choices offered to staff: callback token -> minimum receipt age in days (None = every receipt).
AGE_CHOICES: dict[str, int | None] = {"1": 1, "7": 7, "30": 30, "all": None}
# Receipts rejected per run; a larger queue is finished by running the clear again.
CLEAR_BATCH = 200
CLEAR_NOTE = "پاکسازی گروهی صف رسید"
CARD_SYNC_PAUSE_SECONDS = 0.05  # about 20 cards per second, below Telegram's overall limit
AGE_ERROR = "بازهٔ پاکسازی نامعتبر است"


@dataclass(frozen=True, slots=True)
class ClearPreview:
    """What a clear with these rules would reject right now."""

    count: int
    amount: int


@dataclass(frozen=True, slots=True)
class ClearResult:
    rejected_ids: list[int]
    skipped: int
    remaining: int

    @property
    def rejected(self) -> int:
        return len(self.rejected_ids)


def parse_age(token: str) -> int | None:
    """Days for an age token from ``AGE_CHOICES``; ``ValueError`` for anything else."""
    if token not in AGE_CHOICES:
        raise ValueError(AGE_ERROR)
    return AGE_CHOICES[token]


def _clearable(shop_id: int | None, days: int | None, now: datetime) -> ColumnElement[bool]:
    """Receipts of the shop's queue older than ``days``; the query outer-joins ``Order``."""
    conditions = [receipt_queue_clause(shop_id), ~money_may_still_move(Payment.id)]
    if days is not None:
        received_at = func.coalesce(Payment.receipt_at, Payment.created_at)
        conditions.append(received_at <= now - timedelta(days=int(days)))
    return and_(*conditions)


async def preview_clear(
    session: AsyncSession, *, shop_id: int | None, days: int | None, now: datetime | None = None
) -> ClearPreview:
    clause = _clearable(shop_id, days, now or datetime.now(timezone.utc))
    count, amount = (await session.execute(
        select(func.count(), func.coalesce(func.sum(Payment.amount), 0))
        .select_from(Payment)
        .outerjoin(Order, Order.id == Payment.order_id)
        .where(clause)
    )).one()
    return ClearPreview(count=int(count or 0), amount=int(amount or 0))


async def _lock_if_clearable(session: AsyncSession, payment_id: int, clause: ColumnElement[bool]) -> Payment | None:
    """The payment, row-locked, when it still matches the clear rules at this moment."""
    return (await session.execute(
        select(Payment)
        .outerjoin(Order, Order.id == Payment.order_id)
        .where(Payment.id == int(payment_id), clause)
        .with_for_update(of=Payment)
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()


async def _reject_one(
    session: AsyncSession,
    payment_id: int,
    telegram_id: int | None,
    *,
    shop_id: int | None,
    clause: ColumnElement[bool],
    reviewer_tg: int,
    notify: bool,
) -> bool:
    """Reject one receipt with its notice in one commit; False when it no longer qualifies."""
    try:
        payment = await _lock_if_clearable(session, payment_id, clause)
        if payment is None:
            await rollback_quiet(session)
            return False
        if notify and telegram_id:
            add_notice(
                session, shop_id=shop_id, bot_user_id=int(payment.user_id), telegram_id=int(telegram_id),
                action=REJECTED_ACTION, service_name=f"#{int(payment_id)}", reason="",
            )
        await reject_payment(session, payment, reviewer_tg, CLEAR_NOTE, sync_review_cards=False)
    except ValueError:
        # Approved or rejected by someone else meanwhile: the claim matched nothing; drop the notice too.
        await rollback_quiet(session)
        return False
    except SQLAlchemyError:
        logger.warning("receipt queue clear failed payment=%s", payment_id, exc_info=True)
        await rollback_quiet(session)
        return False
    return True


async def clear_receipts(
    session: AsyncSession,
    *,
    shop_id: int | None,
    days: int | None,
    reviewer_tg: int,
    notify: bool,
    now: datetime | None = None,
) -> ClearResult:
    """Reject up to ``CLEAR_BATCH`` receipts of the shop's queue older than ``days``, oldest first."""
    clause = _clearable(shop_id, days, now or datetime.now(timezone.utc))
    rows = (await session.execute(
        select(Payment.id, BotUser.telegram_id)
        .outerjoin(Order, Order.id == Payment.order_id)
        .outerjoin(BotUser, BotUser.id == Payment.user_id)
        .where(clause)
        .order_by(Payment.id)
        .limit(CLEAR_BATCH)
    )).all()
    await rollback_quiet(session)  # end the read; each receipt below is its own transaction
    rejected: list[int] = []
    for payment_id, telegram_id in rows:
        if await _reject_one(
            session, int(payment_id), telegram_id, shop_id=shop_id, clause=clause,
            reviewer_tg=reviewer_tg, notify=notify,
        ):
            rejected.append(int(payment_id))
    remaining = (await preview_clear(session, shop_id=shop_id, days=days, now=now)).count
    await rollback_quiet(session)
    return ClearResult(rejected_ids=rejected, skipped=len(rows) - len(rejected), remaining=remaining)


async def sync_cleared_cards(session: AsyncSession, payment_ids: list[int], *, bot: Bot | None) -> None:
    """Mark the staff review cards of rejected receipts as reviewed, throttled; failures are logged only."""
    for payment_id in payment_ids[:CLEAR_BATCH]:
        try:
            await sync_review_messages(session, int(payment_id), bot=bot)
            await session.commit()
        except (TelegramAPIError, SQLAlchemyError, OSError, TimeoutError):
            # The payment is already rejected; a stale card refuses its buttons and updates on the next tap.
            logger.warning("review card sync failed payment=%s", payment_id, exc_info=True)
            await rollback_quiet(session)
        await asyncio.sleep(CARD_SYNC_PAUSE_SECONDS)
