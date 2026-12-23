"""The read-only searches behind the assistant's tools.

Every query is bounded and carries the shop's own scope clause, so whatever a model asks for, it only
ever sees the shop it works for. ``data`` goes to the model (without secrets, see ``assistant_privacy``),
``cards`` go to the person's screen. Service states come from the stored quota cache; nothing here calls
PasarGuard.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from typing import Any

from sqlalchemy import Select, and_, false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import BotUser, Order, Payment, PaymentStatus, Plan, Ticket, TicketStatus, UserService
from app.services.assistant_cards import Card, CardKind
from app.services.broadcast_audience import ENDED_STATUSES, QUOTA_LOW_PERCENT
from app.services.date_display import format_date
from app.services.finance_reports import build_finance_report
from app.services.formatting import format_bytes, format_toman, order_status_fa, ticket_status_fa
from app.services.jalali_date import tehran_time
from app.services.list_query import fold_search_text, ilike_pattern
from app.services.numbers import to_fa_digits
from app.services.payment_method_labels import payment_method_fa
from app.services.service_scope import shop_services_clause
from app.services.shop_scope import payment_shop_clause
from app.services.ticket_scope import ticket_shop_clause
from app.services.user_search import bot_user_search_clause, customer_extra_clause, folded_column
from app.services.users_ops import DEFAULT_EXPIRE_DAYS, days_until, scoped_users_where
from app.services.wallet import wallet_balances_for_scope

ROWS_MAX = 8
RECENT_ORDERS = 5
CUSTOMER_NOT_FOUND = "مشتری با این شناسه در این فروشگاه نیست."
PAYMENT_STATUS_FA: dict[str, str] = {
    PaymentStatus.PENDING.value: "در انتظار بررسی",
    PaymentStatus.APPROVED.value: "تأییدشده",
    PaymentStatus.REJECTED.value: "ردشده",
    PaymentStatus.VOIDED.value: "باطل‌شده",
}
SERVICE_STATE_FA: dict[str, str] = {
    "expired": "تمام‌شده", "limited": "حجم تمام", "disabled": "غیرفعال", "on_hold": "منتظر اتصال اول",
}


@dataclass(frozen=True, slots=True)
class Place:
    """A page, menu or setting of the viewer's own panel."""

    label: str
    where: str
    target: str


@dataclass(frozen=True, slots=True)
class ToolScope:
    """What one conversation may reach: ``shop_id`` None is the platform's own shop."""

    shop_id: int | None
    find_places: Callable[[str], list[Place]]
    # The signed-in person's own record, for preparing changes; without it the conversation only reads.
    staff: dict[str, Any] | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class Found:
    data: dict[str, object]
    cards: tuple[Card, ...] = ()


Runner = Callable[..., Awaitable[Found]]


def person_name(user: BotUser) -> str:
    return (user.full_name or "").strip() or (f"@{user.username}" if user.username else f"مشتری {user.id}")


def _handle(user: BotUser) -> str:
    return f"@{user.username}" if user.username else ""


def card_toman(amount: int | None) -> str:
    return to_fa_digits(format_toman(int(amount or 0)))


def _date(moment: datetime | None) -> str:
    return format_date(moment) if moment else ""


def period_clause(column: ColumnElement[datetime], period: str, now: datetime) -> ColumnElement[bool] | None:
    """Rows of a named Tehran period; None for «any»."""
    local = tehran_time(now)
    today = datetime.combine(local.date(), time.min, tzinfo=local.tzinfo)
    starts = {
        "today": today, "yesterday": today - timedelta(days=1),
        "week": today - timedelta(days=6), "month": today - timedelta(days=29),
    }
    start = starts.get(period)
    if start is None:
        return None
    since = column >= start.astimezone(timezone.utc)
    return and_(since, column < today.astimezone(timezone.utc)) if period == "yesterday" else since


async def count_rows(session: AsyncSession, query: Select) -> int:
    return int(await session.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0)


def customer_card(user: BotUser, *, subtitle: str = "") -> Card:
    badge = "مسدود" if user.is_blocked else ""
    return Card(CardKind.CUSTOMER, person_name(user), subtitle or _handle(user) or "مشتری", badge, int(user.id))


async def find_customers(session: AsyncSession, scope: ToolScope, *, query: str, state: str) -> Found:
    clauses = [scoped_users_where(scope.shop_id), BotUser.is_demo.is_(False)]
    if query:
        match = bot_user_search_clause(query)
        extra = customer_extra_clause(query, shop_id=scope.shop_id)
        clauses.append(or_(false(), *(clause for clause in (match, extra) if clause is not None)))
    if state == "blocked":
        clauses.append(BotUser.is_blocked.is_(True))
    if state == "no_service":
        owns = select(UserService.id).where(UserService.bot_user_id == BotUser.id, shop_services_clause(scope.shop_id))
        clauses.append(~owns.exists())
    rows = select(BotUser).where(*clauses).order_by(BotUser.id.desc())
    users = list(await session.scalars(rows.limit(ROWS_MAX)))
    total = await count_rows(session, select(BotUser.id).where(*clauses))
    data = [
        {"customer_id": int(u.id), "name": person_name(u), "username": _handle(u), "blocked": bool(u.is_blocked)}
        for u in users
    ]
    return Found({"total": total, "customers": data}, tuple(customer_card(u) for u in users))


async def load_customer(session: AsyncSession, scope: ToolScope, customer_id: int) -> BotUser:
    user = await session.scalar(select(BotUser).where(BotUser.id == customer_id, scoped_users_where(scope.shop_id)))
    if user is None:
        raise ValueError(CUSTOMER_NOT_FOUND)
    return user


def service_state(service: UserService, now: datetime) -> str:
    """Persian state from the stored quota; a cancelled or expired service outranks the cached status."""
    if service.is_cancelled:
        return "لغوشده"
    if service.quota_expire_at is not None and service.quota_expire_at <= now:
        return SERVICE_STATE_FA["expired"]
    return SERVICE_STATE_FA.get(str(service.quota_status or ""), "فعال")


def _service_data(service: UserService, owner: BotUser, plan_name: str | None, now: datetime) -> dict[str, object]:
    unlimited = service.activity_limit_bytes == 0
    return {
        "service_id": int(service.id),
        "service": service.pg_username,
        "plan": plan_name or "",
        "customer_id": int(owner.id),
        "customer": person_name(owner),
        "state": service_state(service, now),
        "ends": _date(service.quota_expire_at) or "بدون تاریخ پایان ثبت‌شده",
        "days_left": days_until(service.quota_expire_at, now=now),
        "used": format_bytes(service.activity_used_bytes) if service.activity_used_bytes is not None else "نامعلوم",
        "volume": "نامحدود" if unlimited else (
            format_bytes(service.activity_limit_bytes) if service.activity_limit_bytes else "نامعلوم"
        ),
    }


def _service_card(service: UserService, owner: BotUser, now: datetime) -> Card:
    ends = f"، پایان {to_fa_digits(_date(service.quota_expire_at))}" if service.quota_expire_at else ""
    return Card(
        CardKind.SERVICE, service.pg_username, f"{person_name(owner)}{ends}", service_state(service, now), int(owner.id)
    )


def service_state_clause(state: str, days: int, now: datetime) -> ColumnElement[bool] | None:
    ended = or_(UserService.quota_expire_at <= now, UserService.quota_status == "expired")
    running = or_(UserService.quota_status.is_(None), UserService.quota_status.not_in(ENDED_STATUSES))
    not_over = or_(UserService.quota_expire_at.is_(None), UserService.quota_expire_at > now)
    nearly_used = and_(
        UserService.activity_limit_bytes > 0,
        UserService.activity_used_bytes * 100 >= UserService.activity_limit_bytes * QUOTA_LOW_PERCENT,
    )
    clauses = {
        "active": and_(running, not_over),
        "expiring": and_(running, UserService.quota_expire_at > now, UserService.quota_expire_at <= now + timedelta(days=days)),
        "expired": ended,
        "volume_low": and_(running, not_over, nearly_used),
        "volume_finished": UserService.quota_status == "limited",
        "disabled": UserService.quota_status == "disabled",
    }
    return clauses.get(state)


def _services_query(scope: ToolScope, clauses: list[ColumnElement[bool]]) -> Select:
    return (
        select(UserService, BotUser, Plan.name)
        .join(BotUser, BotUser.id == UserService.bot_user_id)
        .outerjoin(Plan, Plan.id == UserService.plan_id)
        .where(shop_services_clause(scope.shop_id), UserService.is_cancelled.is_(False), *clauses)
    )


async def find_services(
    session: AsyncSession, scope: ToolScope, *, query: str, state: str, days: int = DEFAULT_EXPIRE_DAYS
) -> Found:
    now = datetime.now(timezone.utc)
    clauses: list[ColumnElement[bool]] = [BotUser.is_demo.is_(False)]
    chosen = service_state_clause(state, days, now)
    if chosen is not None:
        clauses.append(chosen)
    if query:
        pattern = ilike_pattern(fold_search_text(query))
        columns = (UserService.pg_username, UserService.display_name, BotUser.full_name, BotUser.username)
        clauses.append(or_(*(folded_column(column).like(pattern, escape="\\") for column in columns)))
    order = (UserService.quota_expire_at.asc(),) if state == "expiring" else (UserService.id.desc(),)
    rows = _services_query(scope, clauses)
    found = (await session.execute(rows.order_by(*order).limit(ROWS_MAX))).all()
    total = await count_rows(session, rows.with_only_columns(UserService.id))
    return Found(
        {"total": total, "services": [_service_data(s, owner, plan, now) for s, owner, plan in found]},
        tuple(_service_card(s, owner, now) for s, owner, _plan in found),
    )


async def customer_details(session: AsyncSession, scope: ToolScope, *, customer_id: int) -> Found:
    user = await load_customer(session, scope, customer_id)
    now = datetime.now(timezone.utc)
    services = (await session.execute(
        _services_query(scope, [UserService.bot_user_id == user.id]).order_by(UserService.id.desc()).limit(ROWS_MAX)
    )).all()
    orders = await find_orders(session, scope, customer_id=customer_id, rows=RECENT_ORDERS)
    balance = (await wallet_balances_for_scope(session, [int(user.id)], shop_id=scope.shop_id)).get(int(user.id), 0)
    data = {
        "customer_id": int(user.id), "name": person_name(user), "username": _handle(user),
        "blocked": bool(user.is_blocked), "joined": _date(user.created_at), "wallet": format_toman(int(balance or 0)),
        "services": [_service_data(s, owner, plan, now) for s, owner, plan in services],
        "orders_total": orders.data["total"], "recent_orders": orders.data["orders"],
    }
    subtitle = f"{to_fa_digits(len(services))} سرویس، کیف پول {card_toman(balance)}"
    return Found(data, (customer_card(user, subtitle=subtitle), *(_service_card(s, o, now) for s, o, _p in services)))


async def find_orders(
    session: AsyncSession, scope: ToolScope, *, customer_id: int = 0, order_id: int = 0, status: str = "any",
    period: str = "any", rows: int = ROWS_MAX,
) -> Found:
    clauses = [Order.reseller_id.is_(None) if scope.shop_id is None else Order.reseller_id == int(scope.shop_id)]
    if customer_id:
        clauses.append(Order.user_id == customer_id)
    if order_id:
        clauses.append(Order.id == order_id)
    if status != "any":
        clauses.append(Order.status == status)
    in_period = period_clause(Order.created_at, period, datetime.now(timezone.utc))
    if in_period is not None:
        clauses.append(in_period)
    query = (
        select(Order, BotUser, Plan.name).join(BotUser, BotUser.id == Order.user_id)
        .outerjoin(Plan, Plan.id == Order.plan_id).where(*clauses)
    )
    found = (await session.execute(query.order_by(Order.id.desc()).limit(rows))).all()
    total, amount = (await session.execute(
        select(func.count(), func.coalesce(func.sum(Order.amount), 0)).select_from(Order).where(*clauses)
    )).one()
    data = [{
        "order_id": int(o.id), "customer_id": int(u.id), "customer": person_name(u), "plan": plan or "",
        "amount": format_toman(int(o.amount or 0)), "status": order_status_fa(o.status), "date": _date(o.created_at),
    } for o, u, plan in found]
    cards = tuple(Card(
        CardKind.ORDER, f"سفارش {to_fa_digits(o.id)}", f"{person_name(u)}، {card_toman(o.amount)}",
        order_status_fa(o.status), int(o.id),
    ) for o, u, _plan in found)
    return Found({"total": int(total), "total_amount": format_toman(int(amount)), "orders": data}, cards)


async def find_payments(
    session: AsyncSession, scope: ToolScope, *, customer_id: int, status: str, period: str
) -> Found:
    clauses = [payment_shop_clause(scope.shop_id)]
    if customer_id:
        clauses.append(Payment.user_id == customer_id)
    if status != "any":
        clauses.append(Payment.status == status)
    if status == PaymentStatus.PENDING.value:
        # «Waiting» means waiting for staff: a payment the customer only started has nothing to review.
        clauses.append(Payment.receipt_at.is_not(None))
    in_period = period_clause(Payment.created_at, period, datetime.now(timezone.utc))
    if in_period is not None:
        clauses.append(in_period)
    base = (
        select(Payment, BotUser).join(BotUser, BotUser.id == Payment.user_id)
        .outerjoin(Order, Order.id == Payment.order_id).where(*clauses)
    )
    found = (await session.execute(base.order_by(Payment.id.desc()).limit(ROWS_MAX))).all()
    total, amount = (await session.execute(
        base.with_only_columns(func.count(), func.coalesce(func.sum(Payment.amount), 0))
    )).one()
    data = [{
        "payment_id": int(p.id), "customer_id": int(u.id), "customer": person_name(u),
        "for": "شارژ کیف پول" if p.is_wallet_topup else f"سفارش {p.order_id}", "method": payment_method_fa(p.method),
        "amount": format_toman(int(p.amount or 0)), "status": PAYMENT_STATUS_FA.get(p.status, p.status),
        "date": _date(p.created_at),
    } for p, u in found]
    cards = tuple(Card(
        CardKind.PAYMENT, f"پرداخت {to_fa_digits(p.id)}", f"{person_name(u)}، {card_toman(p.amount)}",
        PAYMENT_STATUS_FA.get(p.status, p.status), int(p.id),
    ) for p, u in found)
    return Found({"total": int(total), "total_amount": format_toman(int(amount)), "payments": data}, cards)


async def find_tickets(
    session: AsyncSession, scope: ToolScope, *, customer_id: int, status: str, query: str
) -> Found:
    clauses = [ticket_shop_clause(scope.shop_id)]
    statuses = {"waiting": TicketStatus.OPEN.value, "answered": TicketStatus.ANSWERED.value, "closed": TicketStatus.CLOSED.value}
    if status in statuses:
        clauses.append(Ticket.status == statuses[status])
    if customer_id:
        clauses.append(Ticket.user_id == customer_id)
    if query:
        clauses.append(folded_column(Ticket.subject).like(ilike_pattern(fold_search_text(query)), escape="\\"))
    base = select(Ticket, BotUser).join(BotUser, BotUser.id == Ticket.user_id).where(*clauses)
    found = (await session.execute(base.order_by(Ticket.id.desc()).limit(ROWS_MAX))).all()
    total = await count_rows(session, base.with_only_columns(Ticket.id))
    data = [{
        "ticket_id": int(t.id), "customer_id": int(u.id), "customer": person_name(u), "subject": t.subject,
        "status": ticket_status_fa(t.status), "date": _date(t.updated_at),
    } for t, u in found]
    cards = tuple(Card(
        CardKind.TICKET, t.subject, f"{person_name(u)}، تیکت {to_fa_digits(t.id)}", ticket_status_fa(t.status), int(t.id)
    ) for t, u in found)
    return Found({"total": total, "tickets": data}, cards)


async def sales_report(session: AsyncSession, scope: ToolScope, *, period: str) -> Found:
    report = await build_finance_report(session, reseller_id=scope.shop_id, period=period)
    active, ops = report["active"], report["ops"]
    data = {
        "period": report["period_label"], "revenue": format_toman(active["revenue"]),
        "delivered_orders": active["delivered"], "all_orders": active["orders"],
        "average_order": format_toman(active["avg_order"]), "new_customers": active["new_users"],
        "waiting_receipts": ops["pending_receipts"], "open_tickets": ops["open_tickets"],
        "failed_deliveries": ops["delivery_failures"], "expiring_services": ops["expiring_services"],
        "customers_total": ops["total_users"],
    }
    card = Card(
        CardKind.REPORT, f"گزارش فروش، {report['period_label']}",
        f"{card_toman(active['revenue'])} از {to_fa_digits(active['delivered'])} فروش", target=str(report["period"]),
    )
    return Found(data, (card,))


async def find_places(_session: AsyncSession, scope: ToolScope, *, query: str) -> Found:
    places = scope.find_places(query)[:ROWS_MAX]
    return Found(
        {"places": [{"label": place.label, "where": place.where} for place in places]},
        tuple(Card(CardKind.PLACE, place.label, place.where, target=place.target) for place in places),
    )
