"""Move everything one bot account owns to another account of the same person.

Used when somebody who already bought, topped up or invited people becomes the owner of a shop whose owner row was
made without their Telegram. The shop's row cannot move, so the person's records do: money through the wallet and
points services, every other record by its reference to ``bot_users``. A record the target already has of its own is
skipped where it carries nothing (``EMPTY_TRACES``) and refuses the whole move anywhere else. The caller holds both
rows locked, commits, and rolls back on ``HistoryNotMoved``.
"""

from __future__ import annotations

import logging
from functools import lru_cache

from sqlalchemy import Column, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Base
from app.db.models import (
    BotUser,
    CustomerNotice,
    Order,
    OrderDiscount,
    Payment,
    RewardGrant,
    ShopPoints,
    ShopWallet,
)
from app.services.loyalty import credit_points, debit_points
from app.services.shop_closing_rows import ORDERS_ON_THEIR_WAY, payment_on_its_way
from app.services.wallet import credit_wallet, debit_wallet

logger = logging.getLogger(__name__)

# What opening the bot, accepting its terms or receiving a broadcast leaves behind: no money, service or entitlement.
EMPTY_TRACES: frozenset[tuple[str, str]] = frozenset({
    ("bot_user_shops", "bot_user_id"),
    ("terms_acceptances", "bot_user_id"),
    ("marketing_preferences", "user_id"),
    ("funnel_events", "user_id"),
    ("entry_approvals", "bot_user_id"),
    ("purchase_contacts", "user_id"),
    ("referral_events", "referred_id"),
    ("broadcast_unreachable", "user_id"),
    ("broadcast_failures", "bot_user_id"),
    ("broadcast_messages", "user_id"),
    ("campaign_recipients", "user_id"),
    ("channel_post_visits", "bot_user_id"),
    ("service_import_offer_dismissals", "user_id"),
})
# Their balances move through the services; the empty purses stay behind.
PURSES: frozenset[tuple[str, str]] = frozenset({("shop_wallets", "user_id"), ("shop_points", "user_id")})
# They name a person without a foreign key.
PLAIN_REFERENCES = (CustomerNotice.bot_user_id, OrderDiscount.user_id, RewardGrant.source_user_id)

MOVE_REASON = "انتقال موجودی به حساب نمایندگی خودتان"
OPEN_WORK = "این حساب یک سفارش یا پرداخت باز دارد؛ اول آن را تمام یا لغو کنید، بعد دوباره لینک را باز کنید."
NOT_MOVABLE = "سابقهٔ این حساب خودکار منتقل نمی‌شود؛ چیزی تغییر نکرد. با مدیر تماس بگیرید."


class HistoryNotMoved(ValueError):
    """An expected refusal; its message is a fixed Persian text that is safe to show."""


@lru_cache(maxsize=1)
def _person_columns() -> tuple[Column, ...]:
    """Every foreign key to ``bot_users`` except the purses; a table added later is moved by default."""
    found = []
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            points_at_users = any(fk.column.table.name == BotUser.__tablename__ for fk in column.foreign_keys)
            if points_at_users and (table.name, column.name) not in PURSES:
                found.append(column)
    return tuple(found)


async def _assert_nothing_open(session: AsyncSession, user_id: int) -> None:
    """An approval or a delivery that is on its way would still find the old account."""
    waiting = await session.scalar(select(or_(
        select(Order.id).where(Order.user_id == user_id, Order.status.in_(ORDERS_ON_THEIR_WAY)).exists(),
        select(Payment.id).where(Payment.user_id == user_id, payment_on_its_way()).exists(),
    )))
    if waiting:
        raise HistoryNotMoved(OPEN_WORK)


async def _move_money(session: AsyncSession, source: BotUser, target: BotUser) -> None:
    purses = (await session.execute(
        select(ShopWallet.reseller_id, ShopWallet.balance).where(ShopWallet.user_id == source.id, ShopWallet.balance != 0)
    )).all()
    for shop_id, balance in [(None, source.wallet_balance), *purses]:
        amount = int(balance or 0)
        if amount < 0:
            # A debt has no counterpart to pay it from.
            raise HistoryNotMoved(NOT_MOVABLE)
        if amount:
            await debit_wallet(session, source, amount, MOVE_REASON, shop_id=shop_id, commit=False)
            await credit_wallet(session, target, amount, MOVE_REASON, shop_id=shop_id, commit=False)


async def _move_points(session: AsyncSession, source: BotUser, target: BotUser) -> None:
    purses = (await session.execute(
        select(ShopPoints.reseller_id, ShopPoints.balance).where(ShopPoints.user_id == source.id, ShopPoints.balance > 0)
    )).all()
    for shop_id, balance in [(None, source.points_balance), *purses]:
        amount = int(balance or 0)
        if amount <= 0:
            continue
        key = f"account_move:{source.id}:{target.id}:{shop_id or 0}"
        common = {
            "tx_type": "adjust", "source": "account_move", "reference": str(source.id), "description": MOVE_REASON,
            "commit": False, "shop_id": shop_id,
        }
        await debit_points(session, source, amount, idempotency_key=f"{key}:out", **common)
        await credit_points(session, target, amount, idempotency_key=f"{key}:in", **common)


async def _move_column(session: AsyncSession, column: Column, source_id: int, target_id: int) -> None:
    try:
        async with session.begin_nested():
            await session.execute(
                update(column.table).where(column == source_id).values({column.name: target_id})
                .execution_options(synchronize_session=False)
            )
    except IntegrityError as exc:
        if (column.table.name, column.name) in EMPTY_TRACES:
            return
        logger.warning("history of account %s not moved: %s.%s", source_id, column.table.name, column.name, exc_info=True)
        raise HistoryNotMoved(NOT_MOVABLE) from exc


async def _move_invitations(session: AsyncSession, source: BotUser, target: BotUser) -> None:
    """Links the person already shared keep working for them, and so does who invited them."""
    shared, unused = source.referral_code, target.referral_code
    source.referral_code = f"moved-{source.id}"
    await session.flush()  # The code is unique, so it must be free first.
    target.referral_code = shared
    await session.flush()
    source.referral_code = unused
    if target.referred_by_id is None:
        target.referred_by_id, target.referral_shop_id = source.referred_by_id, source.referral_shop_id
    if target.referred_by_id == target.id:
        target.referred_by_id = None


async def move_history(session: AsyncSession, source: BotUser, target: BotUser) -> None:
    """Give ``target`` everything ``source`` owns. Raises ``HistoryNotMoved``; the caller commits or rolls back."""
    source_id, target_id = int(source.id), int(target.id)
    await _assert_nothing_open(session, source_id)
    await _move_money(session, source, target)
    await _move_points(session, source, target)
    await session.flush()
    for column in (*_person_columns(), *(reference.property.columns[0] for reference in PLAIN_REFERENCES)):
        await _move_column(session, column, source_id, target_id)
    await session.refresh(source)
    await session.refresh(target)
    await _move_invitations(session, source, target)
    await session.flush()
