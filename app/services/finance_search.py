"""What the search box of the «مالی» lists looks in, for the web panel and the Mini App alike."""

from __future__ import annotations

from typing import Any

from sqlalchemy import ColumnElement, Select, String, cast, func, or_, select
from sqlalchemy.orm import InstrumentedAttribute, selectinload

from app.db.models import BotUser, Order, Payment, Plan
from app.services.list_query import ilike_pattern


def _contains(column: InstrumentedAttribute[Any], pattern: str) -> ColumnElement[bool]:
    return func.lower(cast(column, String)).like(pattern, escape="\\")


def order_search_clause(search: str) -> ColumnElement[bool]:
    pattern = ilike_pattern(search.casefold())
    columns = (
        Order.id, Order.status, Order.payment_method, Order.amount, Order.note, Order.user_id, Order.plan_id,
        BotUser.username, BotUser.full_name, BotUser.telegram_id, Plan.name,
    )
    return or_(*(_contains(column, pattern) for column in columns))


def payment_search_clause(search: str) -> ColumnElement[bool]:
    needle = search.casefold()
    pattern = ilike_pattern(needle)
    columns = (
        Payment.id, Payment.user_id, Payment.order_id, Payment.amount, Payment.status, Payment.method,
        Payment.review_note, BotUser.username, BotUser.full_name, BotUser.telegram_id,
    )
    parts = [_contains(column, pattern) for column in columns]
    if "شارژ" in needle:
        parts.append(Payment.is_wallet_topup.is_(True))
    if "خرید" in needle:
        parts.append(Payment.is_wallet_topup.is_(False))
    return or_(*parts)


def order_list_query(shop_id: int | None, search: str = "") -> Select[Any]:
    """The orders of one shop (None = platform), newest first, with their plan and customer loaded."""
    query = select(Order).where(Order.reseller_id.is_(None) if shop_id is None else Order.reseller_id == int(shop_id))
    if search:
        query = (
            query.outerjoin(BotUser, BotUser.id == Order.user_id).outerjoin(Plan, Plan.id == Order.plan_id)
            .where(order_search_clause(search))
        )
    return query.options(selectinload(Order.plan), selectinload(Order.user)).order_by(Order.id.desc())
