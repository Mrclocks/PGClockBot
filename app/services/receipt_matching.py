"""Suggest pending receipts whose amount matches a payment, inside one shop."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from datetime import timedelta
from typing import TypedDict

from sqlalchemy import select, true
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import Order, Payment, PaymentStatus
from app.services.shop_scope import payment_shop_clause
from app.services.users import on

logger = logging.getLogger(__name__)

DEFAULT_WINDOW_MINUTES = 120
MATCHES_PER_PAYMENT = 5


class ReceiptMatch(TypedDict):
    id: int
    order_id: int | None
    amount: int
    user_id: int


async def receipt_matches(
    session: AsyncSession, payment_ids: Iterable[int], *, window_minutes: int, shop_id: int | None
) -> dict[int, list[ReceiptMatch]]:
    """Other pending payments with the same amount near each payment, newest first, in one query.

    A shop only ever sees its own payments; ``None`` sees the platform's.
    """
    ids = sorted({int(payment_id) for payment_id in payment_ids})
    if not ids:
        return {}
    window = timedelta(minutes=max(5, min(24 * 60, window_minutes)))
    shown = aliased(Payment)
    near = (
        select(Payment.id, Payment.order_id, Payment.amount, Payment.user_id, Payment.created_at)
        .outerjoin(Order, Order.id == Payment.order_id)
        .where(
            Payment.id != shown.id,
            Payment.status == PaymentStatus.PENDING.value,
            Payment.amount == shown.amount,
            Payment.created_at >= shown.created_at - window,
            Payment.created_at <= shown.created_at + window,
            payment_shop_clause(shop_id),
        )
        .order_by(Payment.created_at.desc())
        .limit(MATCHES_PER_PAYMENT)
        .correlate(shown)
        .lateral("near")
    )
    rows = await session.execute(
        select(shown.id.label("shown_id"), near).join(near, true()).where(shown.id.in_(ids))
        .order_by(shown.id, near.c.created_at.desc())
    )
    matches: dict[int, list[ReceiptMatch]] = {}
    for row in rows:
        matches.setdefault(int(row.shown_id), []).append(
            ReceiptMatch(id=row.id, order_id=row.order_id, amount=row.amount, user_id=row.user_id)
        )
    return matches


def _window(values: Mapping[str, str]) -> int:
    try:
        return int(values.get("receipt_match_window_minutes") or DEFAULT_WINDOW_MINUTES)
    except ValueError:
        return DEFAULT_WINDOW_MINUTES


async def receipt_matches_for_page(
    session: AsyncSession, payments: Iterable[Payment], values: Mapping[str, str], *, shop_id: int | None
) -> dict[int, list[ReceiptMatch]]:
    """The suggestions beside the receipts of a page, by the shop's settings; empty when they fail."""
    if not on(values.get("receipt_auto_match_enabled", "1")):
        return {}
    waiting = [int(p.id) for p in payments if p.status == PaymentStatus.PENDING.value and p.receipt_file_id]
    try:
        # A savepoint: a failed suggestion must not expire the rows the page still renders.
        async with session.begin_nested():
            return await receipt_matches(session, waiting, window_minutes=_window(values), shop_id=shop_id)
    except SQLAlchemyError:
        logger.warning("receipt match suggestions failed", exc_info=True)
        return {}
