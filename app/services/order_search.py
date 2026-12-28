"""Find orders and payments by what staff type in the finance search box.

The words match anywhere, as before, in the same columns. Two things keep it cheap on a large
table: the customer and the plan are looked up once instead of once per order, and a column that
holds only a number is skipped when the search has a character no number has.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import ColumnElement, Select, String, cast, func, or_, select
from sqlalchemy.orm import selectinload

from app.db.models import BotUser, Order, Payment, Plan
from app.services.list_query import ilike_pattern

_IN_A_NUMBER = re.compile(r"-?\d*")


def _contains(column: Any, pattern: str) -> ColumnElement[bool]:
    """Case-insensitive substring match."""
    return func.lower(cast(column, String)).like(pattern, escape="\\")


def _any_contains(needle: str, *, texts: tuple[Any, ...], numbers: tuple[Any, ...]) -> list[ColumnElement[bool]]:
    pattern = ilike_pattern(needle)
    columns = (*texts, *numbers) if _IN_A_NUMBER.fullmatch(needle) else texts
    return [_contains(column, pattern) for column in columns]


def _customer_matches(needle: str) -> ColumnElement[bool]:
    return or_(*_any_contains(needle, texts=(BotUser.username, BotUser.full_name), numbers=(BotUser.telegram_id,)))


def order_search_clause(search: str) -> ColumnElement[bool]:
    needle = search.casefold()
    return or_(
        *_any_contains(
            needle,
            texts=(Order.status, Order.payment_method, Order.note),
            numbers=(Order.id, Order.amount, Order.user_id, Order.plan_id),
        ),
        Order.user_id.in_(select(BotUser.id).where(_customer_matches(needle))),
        Order.plan_id.in_(select(Plan.id).where(*_any_contains(needle, texts=(Plan.name,), numbers=()))),
    )


def payment_search_clause(search: str) -> ColumnElement[bool]:
    needle = search.casefold()
    parts = _any_contains(
        needle,
        texts=(Payment.status, Payment.method, Payment.review_note),
        numbers=(Payment.id, Payment.user_id, Payment.order_id, Payment.amount),
    )
    parts.append(Payment.user_id.in_(select(BotUser.id).where(_customer_matches(needle))))
    if "شارژ" in needle:
        parts.append(Payment.is_wallet_topup.is_(True))
    if "خرید" in needle:
        parts.append(Payment.is_wallet_topup.is_(False))
    return or_(*parts)


def order_list_query(shop_id: int | None, search: str = "") -> Select[Any]:
    """The orders of one shop (None = platform), newest first, with their plan and customer loaded."""
    query = select(Order).where(Order.reseller_id.is_(None) if shop_id is None else Order.reseller_id == int(shop_id))
    if search:
        query = query.where(order_search_clause(search))
    return query.options(selectinload(Order.plan), selectinload(Order.user)).order_by(Order.id.desc())
