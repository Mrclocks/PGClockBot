"""Cashback as a gift of volume or days: a ``volume`` or ``duration`` cashback rule gives the buyer a
gift they put on a service of their choice, instead of money in the wallet.

Gift rules are counted apart from money rules: a purchase may earn money cashback and, separately,
at most one gift (the first gift rule in priority order that applies and is within its monthly
count). The shop's money budget does not apply to gifts; the cost of a gift is charged when it is
applied, like an add-on. Runs after a delivery commits, only writes a ``reward_grants`` row, and is
safe to run twice (one gift per order, by key). Voids and cancellations take back an unused gift
through ``reward_grants.cancel_order_grants``.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, CashbackRule, Order, OrderStatus, RewardGrant
from app.services.cashback import (
    DEFAULT_HOLD_HOURS,
    GIFT_MODES,
    MAX_HOLD_HOURS,
    Purchase,
    active_rules,
    cashback_enabled,
    int_setting,
    month_start,
    purchase_for_order,
    rule_applies,
)
from app.services.cashback_rules import DEFAULT_GIFT_EXPIRE_DAYS, GIFT_EXPIRE_KEY, MAX_GIFT_EXPIRE_DAYS
from app.services.db_safe import rollback_and_reload
from app.services.reward_grants import (
    SOURCE_CASHBACK,
    GrantRequest,
    GrantStatus,
    gift_terms,
    hold_with_cancel_window,
    issue_grant,
    shop_clause,
)

logger = logging.getLogger(__name__)


def gift_issue_key(shop_id: int | None, order_id: int) -> str:
    return f"cashback-gift:{int(shop_id or 0)}:{int(order_id)}"


async def _within_monthly_count(
    session: AsyncSession, rule: CashbackRule, *, user_id: int, shop_id: int | None, at: datetime,
) -> bool:
    if rule.customer_max_count is None:
        return True
    # Concurrent deliveries for one buyer count one after the other; the lock ends with the commit.
    await session.execute(select(BotUser.id).where(BotUser.id == int(user_id)).with_for_update())
    given = await session.scalar(
        select(func.count(RewardGrant.id)).where(
            RewardGrant.user_id == int(user_id), shop_clause(shop_id),
            RewardGrant.source == SOURCE_CASHBACK, RewardGrant.source_rule_id == int(rule.id),
            RewardGrant.created_at >= month_start(at), RewardGrant.status != str(GrantStatus.CANCELLED),
        )
    )
    return int(given or 0) < int(rule.customer_max_count)


def gift_rule_amount(rule: CashbackRule, purchase: Purchase) -> int:
    """The gift one rule gives this purchase; 0 for a money rule or when it does not apply."""
    if rule.mode not in GIFT_MODES or purchase.amount <= 0 or not rule_applies(rule, purchase):
        return 0
    return max(0, int(rule.gift_amount or 0))


async def quote_gift(session: AsyncSession, order: Order, *, at: datetime) -> tuple[CashbackRule, int] | None:
    """The gift rule and amount this order earns now, or ``None``."""
    shop_id = order.reseller_id
    if int(order.amount or 0) <= 0 or not await cashback_enabled(session, shop_id):
        return None
    rules = [rule for rule in await active_rules(session, shop_id) if rule.mode in GIFT_MODES]
    if not rules:
        return None
    purchase = await purchase_for_order(session, order, at=at)
    for rule in rules:
        amount = gift_rule_amount(rule, purchase)
        if amount and await _within_monthly_count(
            session, rule, user_id=int(order.user_id), shop_id=shop_id, at=at,
        ):
            return rule, amount
    return None


async def gift_for_order(session: AsyncSession, order: Order, *, now: datetime | None = None) -> RewardGrant | None:
    """Issue this delivered order's cashback gift once; ``None`` when it earns none or has one."""
    now = now or datetime.now(timezone.utc)
    if order.status != OrderStatus.DELIVERED.value:
        return None
    order_id, shop_id, user_id = int(order.id), order.reseller_id, int(order.user_id)
    quote = await quote_gift(session, order, at=now)
    if quote is None:
        return None
    rule, amount = quote
    terms = await gift_terms(session, shop_id, str(rule.mode), amount)
    if terms is None:
        return None
    hours = await int_setting(session, "cashback_hold_hours", DEFAULT_HOLD_HOURS, shop_id, upper=MAX_HOLD_HOURS)
    available_at = now + timedelta(hours=await hold_with_cancel_window(session, shop_id, hours))
    expire_days = await int_setting(session, GIFT_EXPIRE_KEY, DEFAULT_GIFT_EXPIRE_DAYS, shop_id,
                                    upper=MAX_GIFT_EXPIRE_DAYS)
    grant = await issue_grant(session, GrantRequest(
        shop_id=shop_id, user_id=user_id, source=SOURCE_CASHBACK, issue_key=gift_issue_key(shop_id, order_id),
        kind=terms.kind, amount=terms.amount, available_at=available_at,
        expires_at=available_at + timedelta(days=max(1, expire_days)),
        source_order_id=order_id, source_rule_id=int(rule.id), plan_id=terms.plan_id, plan_name=terms.plan_name,
    ))
    await session.commit()
    return grant


async def gift_after_delivery(session: AsyncSession, order: Order) -> bool:
    """Best effort after a committed delivery: a failed gift never undoes the sale. False when it failed."""
    order_id = int(order.id)
    try:
        await gift_for_order(session, order)
    except Exception:  # noqa: BLE001 - optional reward after a committed delivery; logged
        logger.warning("cashback gift failed order=%s", order_id, exc_info=True)
        await rollback_and_reload(session, order)
        return False
    return True
