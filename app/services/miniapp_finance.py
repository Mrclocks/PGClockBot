"""The «مالی» of the Mini App: the orders and payments of one shop, voiding a wrong payment, and the sales report.

The lists hold what the web panel's hold, searched the same way, a page at a time by id. Receipts that wait for a
decision have their own module (``receipt_review``).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, OrderStatus, Payment, PaymentMethod, PaymentStatus, PaymentVoid
from app.services.assistant_queries import PAYMENT_STATUS_FA
from app.services.customer_orders import KIND_PURCHASE, order_kind
from app.services.dashboard_trend import sales_trend
from app.services.finance_payment_list import payment_list_query
from app.services.finance_reports import (
    enrich_period_bucket,
    normalize_report_period,
    report_period_start,
    shop_payment_method_breakdown,
)
from app.services.formatting import customer_name, order_status_fa
from app.services.home_overview import shop_period_stats
from app.services.miniapp_staff import MiniStaff
from app.services.miniapp_staff_actor import desk_staff
from app.services.notifications import actor_label_from_staff
from app.services.order_search import order_list_query, payment_search_clause
from app.services.payment_method_labels import payment_method_fa
from app.services.payment_voids import (
    OPEN_VOID_STATUSES,
    STATUS_LABELS,
    VOIDABLE_METHODS,
    list_voids,
    offers_void,
    void_and_notify,
)
from app.services.person_tags import PersonTags, people_by_id, tags_of

PAGE_SIZE = 30
SEARCH_MAX = 64
ORDERS_PERMISSION = "orders"
PAYMENTS_PERMISSION = "payments"
VOID_PERMISSION = "payment_void"
TOPUP = "شارژ کیف پول"
METHOD_LABELS = {PaymentMethod.STAFF_FREE.value: "رایگان مدیر"}
UNKNOWN_METHOD = "نامشخص"
# A list says nothing about the usual ending; only what still waits or went wrong is written.
_ORDER_TONES = {
    OrderStatus.PENDING.value: "warn", OrderStatus.AWAITING_RECEIPT.value: "warn",
    OrderStatus.AWAITING_APPROVAL.value: "warn", OrderStatus.PAID.value: "warn", OrderStatus.DELIVERING.value: "warn",
    OrderStatus.REJECTED.value: "danger", OrderStatus.CANCELLED.value: "danger",
}
# Paid, but the service was never made; the panel calls such an order the same.
_STUCK = "گیرکرده"
_STUCK_STATUSES = frozenset({OrderStatus.PAID.value, OrderStatus.DELIVERING.value})
_PAYMENT_TONES = {
    PaymentStatus.PENDING.value: "warn", PaymentStatus.REJECTED.value: "danger", PaymentStatus.VOIDED.value: "danger",
}


def _iso(moment: datetime | None) -> str | None:
    if moment is None:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).isoformat()


def clean_search(raw: str) -> str:
    return " ".join(raw.split())[:SEARCH_MAX]


def _person(user: BotUser | None, user_id: int, tags: PersonTags) -> dict[str, Any]:
    return {
        "customer_id": int(user_id or 0), "name": customer_name(user, fallback_id=user_id),
        "tags": [mark.as_item() for mark in tags.get(int(user_id or 0), [])],
    }


def _order_subject(order: Order) -> str:
    kind = order_kind(order)
    plan = order.plan.name if order.plan is not None else ""
    return " · ".join(part for part in ("" if kind == KIND_PURCHASE and plan else kind, plan) if part)


def _order_status(order: Order) -> str:
    return _STUCK if order.status in _STUCK_STATUSES and order.service_id is None else order_status_fa(order.status)


async def _total(session: AsyncSession, query: Select[Any]) -> int:
    return int(await session.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0)


def _order_item(order: Order, tags: PersonTags) -> dict[str, Any]:
    return {
        "id": int(order.id), **_person(order.user, order.user_id, tags), "subject": _order_subject(order),
        "amount": int(order.amount or 0), "created_at": _iso(order.created_at), "status": _order_status(order),
        "tone": _ORDER_TONES.get(order.status, ""), "method": payment_method_fa(order.payment_method, fallback=UNKNOWN_METHOD),
        "service_id": int(order.service_id) if order.service_id else None,
    }


async def orders_page(
    session: AsyncSession, who: MiniStaff, *, search: str = "", customer_id: int = 0, before_id: int = 0
) -> dict[str, Any]:
    """The shop's orders, newest first; ``customer_id`` keeps one person's."""
    who.require(ORDERS_PERMISSION)
    staff = await desk_staff(session, who)
    query = order_list_query(who.shop_id, clean_search(search))
    if customer_id:
        query = query.where(Order.user_id == int(customer_id))
    # The number over the list is read with its first page only.
    total = None if before_id else await _total(session, query)
    if before_id:
        query = query.where(Order.id < int(before_id))
    rows = list((await session.scalars(query.limit(PAGE_SIZE + 1))).all())
    shown = rows[:PAGE_SIZE]
    tags = await tags_of(session, staff, [order.user for order in shown])
    return {"items": [_order_item(order, tags) for order in shown], "has_more": len(rows) > PAGE_SIZE, "total": total}


async def _orders_of(session: AsyncSession, payments: Iterable[Payment], shop_id: int | None) -> dict[int, Order]:
    ids = {int(payment.order_id) for payment in payments if payment.order_id}
    if not ids:
        return {}
    return {int(order.id): order for order in (await session.scalars(order_list_query(shop_id).where(Order.id.in_(ids)))).all()}


def _may_be_voided(payment: Payment, order: Order | None, void: PaymentVoid | None) -> bool:
    if void is not None:
        return void.status in OPEN_VOID_STATUSES
    if payment.is_wallet_topup:
        return payment.status == PaymentStatus.APPROVED.value and payment.method in VOIDABLE_METHODS
    return offers_void(payment, order)


def _open_void(void: PaymentVoid | None) -> dict[str, Any] | None:
    """A void that did not finish; going on with it repeats the choices it was started with."""
    if void is None or void.status not in OPEN_VOID_STATUSES:
        return None
    return {"reason": void.reason or "", "refund": bool(void.refund_amount)}


def _payment_status(payment: Payment, void: PaymentVoid | None) -> tuple[str, str]:
    if void is not None and void.status in OPEN_VOID_STATUSES:
        return STATUS_LABELS[void.status], "warn"
    return PAYMENT_STATUS_FA.get(payment.status, payment.status), _PAYMENT_TONES.get(payment.status, "")


async def payments_page(session: AsyncSession, who: MiniStaff, *, search: str = "", before_id: int = 0) -> dict[str, Any]:
    """Every payment of the shop, newest first, with whether the viewer may void it."""
    who.require(PAYMENTS_PERMISSION)
    staff = await desk_staff(session, who)
    needle = clean_search(search)
    query = payment_list_query(who.shop_id, waiting=False)
    if needle:
        query = query.where(payment_search_clause(needle))
    total = None if before_id else await _total(session, query)
    if before_id:
        query = query.where(Payment.id < int(before_id))
    rows = list((await session.scalars(query.limit(PAGE_SIZE + 1))).all())
    shown = rows[:PAGE_SIZE]
    people = await people_by_id(session, [payment.user_id for payment in shown])
    tags = await tags_of(session, staff, people.values())
    orders = await _orders_of(session, shown, who.shop_id)
    voids = await list_voids(session, [int(payment.id) for payment in shown])
    may_void = who.can(VOID_PERMISSION)
    items = []
    for payment in shown:
        order, void = orders.get(int(payment.order_id or 0)), voids.get(int(payment.id))
        status, tone = _payment_status(payment, void)
        items.append({
            "id": int(payment.id), **_person(people.get(int(payment.user_id or 0)), payment.user_id, tags),
            "subject": TOPUP if payment.is_wallet_topup else _order_subject(order) if order else "",
            "is_topup": bool(payment.is_wallet_topup), "order_id": int(payment.order_id) if payment.order_id else None,
            "amount": int(payment.amount or 0), "created_at": _iso(payment.created_at), "status": status, "tone": tone,
            "method": payment_method_fa(payment.method, fallback=UNKNOWN_METHOD), "note": payment.review_note or "",
            "can_void": may_void and _may_be_voided(payment, order, void), "open_void": _open_void(void),
        })
    return {"items": items, "has_more": len(rows) > PAGE_SIZE, "total": total}


async def void_payment(
    session: AsyncSession, who: MiniStaff, payment_id: int, *, reason: str, refund_to_wallet: bool, is_fake: bool
) -> str:
    """Void an approved payment of this shop; repeating it finishes or reports the same void. Returns its state."""
    who.require(VOID_PERMISSION)
    staff = await desk_staff(session, who)
    void = await void_and_notify(
        session, int(payment_id), shop_id=who.shop_id, actor=actor_label_from_staff(staff) or "", reason=reason,
        refund_to_wallet=refund_to_wallet, is_fake=is_fake,
    )
    return STATUS_LABELS.get(void.status, void.status)


async def sales_report(session: AsyncSession, who: MiniStaff, period: str) -> dict[str, Any]:
    """The figures of the panel's report: its period's sales, and the chart of the last 7 or 30 days with its change."""
    who.require(ORDERS_PERMISSION, PAYMENTS_PERMISSION)
    chosen = normalize_report_period(period)
    trend = await sales_trend(session, reseller_id=who.shop_id, days=30 if chosen == "month" else 7)
    methods = await shop_payment_method_breakdown(
        session, reseller_id=who.shop_id, since=report_period_start(chosen)
    )
    sales = enrich_period_bucket((await shop_period_stats(session, reseller_id=who.shop_id))[chosen])
    return {
        "period": chosen, "change_pct": trend["change_pct"],
        **{key: int(sales[key]) for key in ("revenue", "delivered", "orders", "avg_order", "new_users")},
        "days": [{"date": day["date"], "weekday": day["weekday"], "revenue": day["revenue"]} for day in trend["days"]],
        "methods": [
            {
                "label": METHOD_LABELS.get(row["method"]) or payment_method_fa(row["method"], fallback=UNKNOWN_METHOD),
                "method": row["method"], "amount": row["amount"], "count": row["count"], "share_pct": row["share_pct"],
            }
            for row in methods
        ],
    }
