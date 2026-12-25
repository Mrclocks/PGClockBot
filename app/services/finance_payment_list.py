"""Which payments the «مالی» lists show: «پرداخت‌ها» holds every payment of one shop, «منتظر» only its open receipts."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Select, func, select

from app.db.models import BotUser, Order, Payment
from app.services.demo_users import non_demo_customer
from app.services.shop_scope import payment_shop_clause, pending_receipt_clause


def payment_list_query(shop_id: int | None, *, waiting: bool) -> Select[Any]:
    """Payments of one shop (None = platform), with ``Order`` and the payer joined for the search.

    ``waiting`` keeps only receipts someone must decide on, by the same rule as the counts on the home page.
    """
    query = (
        select(Payment)
        .outerjoin(Order, Order.id == Payment.order_id)
        .outerjoin(BotUser, BotUser.id == Payment.user_id)
    )
    if not waiting:
        return query.where(payment_shop_clause(shop_id)).order_by(Payment.id.desc())
    return query.where(pending_receipt_clause(shop_id), non_demo_customer(Payment.user_id)).order_by(
        func.coalesce(Payment.receipt_at, Payment.created_at).asc(), Payment.id.asc()
    )


def count_of(query: Select[Any]) -> Select[tuple[int]]:
    """How many payments ``query`` holds, without loading them."""
    return query.with_only_columns(func.count(Payment.id), maintain_column_froms=True).order_by(None)
