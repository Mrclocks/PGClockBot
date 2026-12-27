"""Do customers stay? Renewal income and the customers a shop lost in the last thirty days.

Everything comes from the shop's own delivered orders, never from the panel or the current services, so a service
that was cleaned up afterwards still counts. The end of a purchase is its delivery plus the plan's days:

- *due*: customers with a purchase that ended inside the window;
- *lost*: those of them who bought nothing that runs past the window.

The window closes a few days ago (``GRACE_DAYS``), because many customers renew a little late.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TypedDict

from sqlalchemy import Integer, and_, case, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, OrderStatus, Plan
from app.services.dashboard_trend import change_percent
from app.services.demo_users import non_demo_customer
from app.services.formatting import format_toman
from app.services.plan_change_notes import DIFFERENCE_NOTE_PATTERN

WINDOW_DAYS = 30
GRACE_DAYS = 7
# Purchases older than this are not read; a plan longer than that is not something a shop sells.
HISTORY_DAYS = 730
RENEWAL_NOTE = "renew:%"
ADDON_NOTE = "svc_addon:%"


class RetentionReport(TypedDict):
    renewal_amount: int
    renewal_count: int
    renewal_change_pct: int | None  # against the thirty days before; None when there was nothing then
    renewal_share_pct: int
    due_customers: int
    lost_customers: int
    churn_pct: int | None  # None when nobody was due


def _percent(part: int, whole: int) -> int:
    return round(part * 100 / whole) if whole > 0 else 0


def _shop_orders(shop_id: int | None):
    """Delivered orders of real customers of one shop (``None`` = the platform's own shop)."""
    return and_(
        Order.reseller_id.is_(None) if shop_id is None else Order.reseller_id == int(shop_id),
        Order.status == OrderStatus.DELIVERED.value,
        non_demo_customer(Order.user_id),
    )


def _delivered_at():
    # Orders delivered before the column existed have only their creation time.
    return func.coalesce(Order.delivered_at, Order.created_at)


async def _renewal_income(session: AsyncSession, shop_id: int | None, now: datetime) -> tuple[int, int, int, int]:
    """(renewal income, renewals, renewal income of the thirty days before, all income) of the window."""
    since = now - timedelta(days=WINDOW_DAYS)
    # A plan change inside a period pays for more of it; it neither renews nor lengthens it.
    is_renewal = and_(Order.note.like(RENEWAL_NOTE), Order.note.not_like(DIFFERENCE_NOTE_PATTERN))
    is_recent = _delivered_at() >= since
    row = (await session.execute(
        select(
            func.coalesce(func.sum(Order.amount).filter(is_renewal, is_recent), 0),
            func.count().filter(is_renewal, is_recent),
            func.coalesce(func.sum(Order.amount).filter(is_renewal, ~is_recent), 0),
            func.coalesce(func.sum(Order.amount).filter(is_recent), 0),
        ).where(_shop_orders(shop_id), _delivered_at() >= since - timedelta(days=WINDOW_DAYS))
    )).one()
    return int(row[0]), int(row[1]), int(row[2]), int(row[3])


async def _due_and_lost(session: AsyncSession, shop_id: int | None, now: datetime) -> tuple[int, int]:
    """How many customers had a purchase end in the window, and how many of them have nothing running past it."""
    end_to = now - timedelta(days=GRACE_DAYS)
    end_from = end_to - timedelta(days=WINDOW_DAYS)
    ends_at = _delivered_at() + func.make_interval(0, 0, 0, cast(Plan.duration_days, Integer))
    never_ends = func.coalesce(Plan.duration_days, 0) <= 0
    ended_in_window = and_(~never_ends, ends_at >= end_from, ends_at < end_to)
    per_customer = (
        select(
            func.bool_or(ended_in_window).label("is_due"),
            func.bool_or(or_(never_ends, ends_at >= end_to)).label("is_kept"),
        )
        .select_from(Order)
        .join(Plan, Plan.id == Order.plan_id)
        .where(
            _shop_orders(shop_id),
            _delivered_at() >= now - timedelta(days=HISTORY_DAYS),
            Plan.is_trial.is_(False),
            or_(Order.note.is_(None), and_(Order.note.not_like(ADDON_NOTE), Order.note.not_like(DIFFERENCE_NOTE_PATTERN))),
        )
        .group_by(Order.user_id)
        .subquery()
    )
    row = (await session.execute(
        select(
            func.count(),
            func.coalesce(func.sum(case((per_customer.c.is_kept.is_(False), 1), else_=0)), 0),
        ).where(per_customer.c.is_due.is_(True))
    )).one()
    return int(row[0]), int(row[1])


async def retention_report(session: AsyncSession, *, shop_id: int | None, now: datetime | None = None) -> RetentionReport:
    now = now or datetime.now(timezone.utc)
    amount, count, before, total = await _renewal_income(session, shop_id, now)
    due, lost = await _due_and_lost(session, shop_id, now)
    return RetentionReport(
        renewal_amount=amount, renewal_count=count, renewal_change_pct=change_percent(amount, before),
        renewal_share_pct=_percent(amount, total), due_customers=due, lost_customers=lost,
        churn_pct=_percent(lost, due) if due else None,
    )


def retention_lines(report: RetentionReport | None, currency: str) -> list[tuple[str, str]]:
    """The report as label and value rows for the bot; empty when it was not read."""
    if report is None:
        return []
    churn = "—" if report["churn_pct"] is None else f"{report['churn_pct']}٪"
    return [
        ("🔄 درآمد تمدید ۳۰ روز", format_toman(report["renewal_amount"], currency)),
        ("📊 سهم تمدید از فروش", f"{report['renewal_share_pct']}٪"),
        ("🚪 مشتری ازدست‌رفته", f"{report['lost_customers']} از {report['due_customers']} ({churn})"),
    ]
