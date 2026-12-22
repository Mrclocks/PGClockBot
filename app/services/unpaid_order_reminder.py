"""One reminder for a purchase its customer left unpaid; off until a shop sets the number of hours.

Only an order the customer could still cancel themselves is reminded (``checkout_cancel``: nothing paid, no receipt,
no online payment in progress), and only the customer's newest order in that shop: someone who bought again is not
asked about the old try. The order is stamped (``orders.unpaid_reminded_at``) by an atomic claim that re-checks all
of this, in the same commit that queues the notice, so an order is reminded at most once. The stamps of the last
seven days also cap how many reminders one customer gets.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, exists, func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import BotUser, Order, OrderStatus
from app.services.checkout_cancel import customer_cancellable_clause
from app.services.customer_notice_queue import add_notice
from app.services.db_safe import rollback_quiet
from app.services.shop_setting_scan import shops_with_setting
from app.services.unpaid_order_settings import HOURS_KEY, WEEKLY_MAX_KEY, reminder_number
from app.services.unpaid_order_texts import UNPAID_ACTION, order_name
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)

# How long after its hour an order is still worth a reminder; switching the setting on does not wake old orders.
REMINDER_WINDOW = timedelta(hours=24)
CAP_WINDOW = timedelta(days=7)
ORDERS_PER_SHOP = 200
OFF_VALUES = ("", "0")
# A rejected receipt is not here: its customer was already told what to do.
UNPAID_STATUSES = (OrderStatus.PENDING.value, OrderStatus.AWAITING_RECEIPT.value)


def _due_clause(shop_id: int | None, hours: int, now: datetime):
    due_at = now - timedelta(hours=hours)
    later = aliased(Order)
    same_shop = later.reseller_id.is_(None) if shop_id is None else later.reseller_id == int(shop_id)
    return and_(
        Order.reseller_id.is_(None) if shop_id is None else Order.reseller_id == int(shop_id),
        Order.created_at <= due_at,
        Order.created_at > due_at - REMINDER_WINDOW,
        Order.unpaid_reminded_at.is_(None),
        Order.amount > 0,
        Order.status.in_(UNPAID_STATUSES),
        customer_cancellable_clause(Order.id),
        ~exists(select(later.id).where(later.user_id == Order.user_id, same_shop, later.id > Order.id)),
    )


async def _recent_reminders(session: AsyncSession, shop_id: int | None, user_ids: list[int], now: datetime) -> dict[int, int]:
    """How many reminders each customer got from this shop in the last seven days."""
    rows = await session.execute(
        select(Order.user_id, func.count())
        .where(
            Order.user_id.in_(user_ids),
            Order.reseller_id.is_(None) if shop_id is None else Order.reseller_id == int(shop_id),
            Order.unpaid_reminded_at > now - CAP_WINDOW,
        )
        .group_by(Order.user_id)
    )
    return {int(user_id): int(count) for user_id, count in rows}


async def remind_shop_orders(
    session: AsyncSession, *, shop_id: int | None, hours: int, weekly_max: int, now: datetime
) -> int:
    """Queue the due reminders of one shop; how many were queued."""
    due = _due_clause(shop_id, hours, now)
    rows = (await session.execute(
        select(Order.id, Order.user_id, BotUser.telegram_id)
        .join(BotUser, BotUser.id == Order.user_id)
        .where(due, BotUser.is_blocked.is_(False))
        .order_by(Order.id)
        .limit(ORDERS_PER_SHOP)
    )).all()
    if not rows:
        return 0
    sent = await _recent_reminders(session, shop_id, [int(row.user_id) for row in rows], now)
    allowed = [row for row in rows if row.telegram_id and sent.get(int(row.user_id), 0) < weekly_max]
    if not allowed:
        return 0
    claimed = set((await session.scalars(
        update(Order)
        .where(Order.id.in_([int(row.id) for row in allowed]), due)
        .values(unpaid_reminded_at=now)
        .returning(Order.id)
        .execution_options(synchronize_session=False)
    )).all())
    for row in allowed:
        if row.id in claimed:
            add_notice(
                session, shop_id=shop_id, bot_user_id=int(row.user_id), telegram_id=int(row.telegram_id),
                action=UNPAID_ACTION, service_name=order_name(row.id), reason="",
            )
    await session.commit()
    return len(claimed)


async def remind_all_shops(session: AsyncSession, *, now: datetime | None = None) -> int:
    """One run for the platform and every shop with a reminder; one failing shop does not stop the others."""
    now = now or datetime.now(timezone.utc)
    total = 0
    for shop_id in (None, *await shops_with_setting(session, HOURS_KEY, except_for=OFF_VALUES)):
        try:
            # 0 pins the platform's own settings (None would follow the request's shop).
            ui = await get_all_settings(session, reseller_id=shop_id or 0)
            hours = reminder_number(ui, HOURS_KEY)
            if hours:
                total += await remind_shop_orders(
                    session, shop_id=shop_id, hours=hours, weekly_max=reminder_number(ui, WEEKLY_MAX_KEY), now=now
                )
        except SQLAlchemyError:
            logger.warning("unpaid order reminder failed shop=%s", shop_id, exc_info=True)
            await rollback_quiet(session)
    return total
