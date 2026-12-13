"""Operator work queues: one definition per queue for the hub badge and the list behind it.

A badge says how many receipts, tickets, cancellations or deliveries wait for staff; tapping it
opens the list. Both read the filters below, so the number on the badge is the number of rows the
list can page through. Every query is scoped to one shop (``shop_id=None`` is the platform).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, func, or_, select, union
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import (
    BotUser,
    DeliveryFailure,
    Order,
    OrderStatus,
    Payment,
    PaymentStatus,
    ServiceCancellation,
    Ticket,
    TicketStatus,
    UserService,
)
from app.services.delivery_failures import missing_delivery_clause
from app.services.demo_users import non_demo_customer
from app.services.service_cancellations import OPEN_OPERATOR_STATUSES
from app.services.ticket_scope import ticket_shop_clause

PAGE_SIZE = 10
# Page numbers travel in callback data; a forged huge page must not become a huge OFFSET.
MAX_PAGE = 9999


@dataclass(frozen=True, slots=True)
class QueuePage:
    """One page of a queue. ``total`` is the badge count; ``page`` is clamped to the last page."""

    items: list[Any]
    total: int
    page: int
    pages: int

    @property
    def has_previous(self) -> bool:
        return self.page > 0

    @property
    def has_next(self) -> bool:
        return self.page + 1 < self.pages


def _clamp(total: int, page: int, page_size: int = PAGE_SIZE) -> tuple[int, int]:
    pages = max(1, -(-int(total) // page_size))
    return min(max(0, int(page)), pages - 1, MAX_PAGE), pages


def _payment_scope(shop_id: int | None) -> ColumnElement[bool]:
    """The payment's own shop: a top-up's purse or the order's shop. Needs an outer join to Order."""
    if shop_id is None:
        return or_(
            and_(Payment.is_wallet_topup.is_(True), Payment.wallet_shop_id.is_(None)),
            and_(Payment.is_wallet_topup.is_(False), Order.reseller_id.is_(None)),
        )
    rid = int(shop_id)
    return or_(
        and_(Payment.is_wallet_topup.is_(True), Payment.wallet_shop_id == rid),
        and_(Payment.is_wallet_topup.is_(False), Order.reseller_id == rid),
    )


def _receipt_filter(shop_id: int | None) -> tuple[ColumnElement[bool], ...]:
    return (
        Payment.status == PaymentStatus.PENDING.value,
        Payment.receipt_file_id.is_not(None),
        non_demo_customer(Payment.user_id),
        _payment_scope(shop_id),
    )


async def count_pending_receipts(session: AsyncSession, *, shop_id: int | None) -> int:
    q = (
        select(func.count())
        .select_from(Payment)
        .outerjoin(Order, Order.id == Payment.order_id)
        .where(*_receipt_filter(shop_id))
    )
    return int(await session.scalar(q) or 0)


async def pending_receipts_page(
    session: AsyncSession, *, shop_id: int | None, page: int
) -> QueuePage:
    """Receipts waiting for review, newest first. Items are ``(Payment, BotUser | None)``."""
    total = await count_pending_receipts(session, shop_id=shop_id)
    page, pages = _clamp(total, page)
    rows = await session.execute(
        select(Payment, BotUser)
        .outerjoin(Order, Order.id == Payment.order_id)
        .outerjoin(BotUser, BotUser.id == Payment.user_id)
        .where(*_receipt_filter(shop_id))
        .order_by(Payment.id.desc())
        .offset(page * PAGE_SIZE)
        .limit(PAGE_SIZE)
    )
    return QueuePage([tuple(r) for r in rows.all()], total, page, pages)


async def pending_receipt_in_queue(
    session: AsyncSession, *, shop_id: int | None, payment_id: int
) -> tuple[Payment, BotUser | None] | None:
    """The receipt when it is still in this shop's queue; ``None`` otherwise."""
    row = (
        await session.execute(
            select(Payment, BotUser)
            .outerjoin(Order, Order.id == Payment.order_id)
            .outerjoin(BotUser, BotUser.id == Payment.user_id)
            .where(Payment.id == int(payment_id), *_receipt_filter(shop_id))
        )
    ).first()
    return (row[0], row[1]) if row else None


def _ticket_filter(shop_id: int | None, *, answered: bool) -> tuple[ColumnElement[bool], ...]:
    status = TicketStatus.ANSWERED if answered else TicketStatus.OPEN
    return (Ticket.status == status.value, non_demo_customer(Ticket.user_id), ticket_shop_clause(shop_id))


async def count_tickets(session: AsyncSession, *, shop_id: int | None, answered: bool = False) -> int:
    """Waiting tickets by default; ``answered=True`` counts those waiting for the customer."""
    q = select(func.count()).select_from(Ticket).where(*_ticket_filter(shop_id, answered=answered))
    return int(await session.scalar(q) or 0)


async def tickets_page(
    session: AsyncSession, *, shop_id: int | None, page: int, answered: bool = False
) -> QueuePage:
    """Items are ``(Ticket, BotUser | None)``, newest first."""
    total = await count_tickets(session, shop_id=shop_id, answered=answered)
    page, pages = _clamp(total, page)
    rows = await session.execute(
        select(Ticket, BotUser)
        .outerjoin(BotUser, BotUser.id == Ticket.user_id)
        .where(*_ticket_filter(shop_id, answered=answered))
        .order_by(Ticket.id.desc())
        .offset(page * PAGE_SIZE)
        .limit(PAGE_SIZE)
    )
    return QueuePage([tuple(r) for r in rows.all()], total, page, pages)


def _cancellation_filter(shop_id: int | None) -> tuple[ColumnElement[bool], ...]:
    scope = (
        ServiceCancellation.reseller_id.is_(None)
        if shop_id is None
        else ServiceCancellation.reseller_id == int(shop_id)
    )
    return (scope, ServiceCancellation.status.in_(OPEN_OPERATOR_STATUSES))


async def count_open_cancellations(session: AsyncSession, *, shop_id: int | None) -> int:
    q = select(func.count()).select_from(ServiceCancellation).where(*_cancellation_filter(shop_id))
    return int(await session.scalar(q) or 0)


async def open_cancellations_page(
    session: AsyncSession, *, shop_id: int | None, page: int
) -> QueuePage:
    """Items are ``(ServiceCancellation, pg_username | None)``, newest first."""
    total = await count_open_cancellations(session, shop_id=shop_id)
    page, pages = _clamp(total, page)
    rows = await session.execute(
        select(ServiceCancellation, UserService.pg_username)
        .outerjoin(UserService, UserService.id == ServiceCancellation.service_id)
        .where(*_cancellation_filter(shop_id))
        .order_by(ServiceCancellation.id.desc())
        .offset(page * PAGE_SIZE)
        .limit(PAGE_SIZE)
    )
    return QueuePage([tuple(r) for r in rows.all()], total, page, pages)


def _delivery_order_ids(shop_id: int | None):
    """Orders with an open delivery failure, plus paid orders still without their delivery."""
    failure_scope = (
        DeliveryFailure.reseller_id.is_(None)
        if shop_id is None
        else DeliveryFailure.reseller_id == int(shop_id)
    )
    order_scope = Order.reseller_id.is_(None) if shop_id is None else Order.reseller_id == int(shop_id)
    failed = select(DeliveryFailure.order_id.label("order_id")).where(
        DeliveryFailure.resolved_at.is_(None), failure_scope
    )
    stuck = select(Order.id.label("order_id")).where(
        Order.status.in_([OrderStatus.PAID.value, OrderStatus.DELIVERING.value]),
        missing_delivery_clause(),
        order_scope,
    )
    return union(failed, stuck).subquery()


async def count_delivery_queue(session: AsyncSession, *, shop_id: int | None) -> int:
    ids = _delivery_order_ids(shop_id)
    q = select(func.count()).select_from(Order).where(Order.id.in_(select(ids.c.order_id)))
    return int(await session.scalar(q) or 0)


async def delivery_queue_page(
    session: AsyncSession, *, shop_id: int | None, page: int, page_size: int = PAGE_SIZE
) -> QueuePage:
    """Items are ``Order`` rows, newest first."""
    total = await count_delivery_queue(session, shop_id=shop_id)
    page, pages = _clamp(total, page, page_size)
    ids = _delivery_order_ids(shop_id)
    rows = await session.scalars(
        select(Order)
        .where(Order.id.in_(select(ids.c.order_id)))
        .order_by(Order.id.desc())
        .offset(page * page_size)
        .limit(page_size)
    )
    return QueuePage(list(rows), total, page, pages)
