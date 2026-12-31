"""SQL rules about one shop's trial orders and purchases, shared by the trial list, the quota and the resets."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import Order, OrderStatus, Plan, UserService

RESELLER_APP_NOTE_PREFIX = "reseller_app:"
ENDED_TRIAL_STATUSES = frozenset({"expired", "limited", "disabled"})
# A trial order that is neither delivered nor closed; its service may still be created.
UNFINISHED_STATUSES = frozenset({OrderStatus.PENDING.value, OrderStatus.PAID.value, OrderStatus.DELIVERING.value})


def shop_order_clause(order: type[Order], shop_id: int | None) -> ColumnElement[bool]:
    return order.reseller_id.is_(None) if shop_id is None else order.reseller_id == int(shop_id)


def purchase_clause(order: type[Order], shop_id: int | None) -> ColumnElement[bool]:
    """A delivered paid order of this shop that is not a trial and not an agency fee."""
    trial_plan = exists(select(Plan.id).where(Plan.id == order.plan_id, Plan.is_trial.is_(True)))
    return and_(
        shop_order_clause(order, shop_id),
        order.status == "delivered",
        order.amount > 0,
        or_(order.note.is_(None), ~order.note.like(f"{RESELLER_APP_NOTE_PREFIX}%")),
        ~trial_plan,
    )


def trial_ended_clause(service: type[UserService], now: datetime) -> ColumnElement[bool]:
    """The trial is over: ended, cancelled, gone from the panel, or renewed with a plan that is no trial."""
    plan = aliased(Plan)
    bought_plan = exists(select(plan.id).where(plan.id == service.plan_id, plan.is_trial.is_(False)))
    status = func.lower(func.trim(func.coalesce(service.quota_status, "")))
    return or_(
        service.id.is_(None),
        service.is_cancelled.is_(True),
        service.panel_missing_at.is_not(None),
        bought_plan,
        and_(
            service.quota_synced_at.is_not(None),
            or_(
                status.in_(sorted(ENDED_TRIAL_STATUSES)),
                and_(service.quota_expire_at.is_not(None), service.quota_expire_at <= now),
            ),
        ),
    )


def has_running_trial_clause(shop_id: int | None, user_column, now: datetime) -> ColumnElement[bool]:
    """Any delivered trial of this shop whose service has not ended, not only the first one."""
    order = aliased(Order)
    service = aliased(UserService)
    return exists(
        select(order.id)
        .join(Plan, Plan.id == order.plan_id)
        .outerjoin(service, service.id == order.service_id)
        .where(
            order.user_id == user_column,
            shop_order_clause(order, shop_id),
            order.status == "delivered",
            Plan.is_trial.is_(True),
            ~trial_ended_clause(service, now),
            # Never read from the panel: it counts as running for its own length, not forever.
            or_(
                service.quota_synced_at.is_not(None),
                Plan.duration_days <= 0,
                order.created_at + Plan.duration_days * timedelta(days=1) > now,
            ),
        )
    )


def is_buyer_clause(shop_id: int | None, user_column) -> ColumnElement[bool]:
    """The customer bought from this shop at least once (a delivered paid order that is not a trial)."""
    purchase = aliased(Order)
    return exists(select(purchase.id).where(purchase.user_id == user_column, purchase_clause(purchase, shop_id)))


def has_unfinished_trial_clause(shop_id: int | None, user_column) -> ColumnElement[bool]:
    """A trial of this shop is ordered but not delivered yet, or waits for a review."""
    order = aliased(Order)
    return exists(
        select(order.id)
        .join(Plan, Plan.id == order.plan_id)
        .where(
            order.user_id == user_column,
            shop_order_clause(order, shop_id),
            order.status.in_(sorted(UNFINISHED_STATUSES)),
            Plan.is_trial.is_(True),
        )
    )
