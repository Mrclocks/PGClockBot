"""The short suggestions above the message box, chosen for this moment.

First what fits the open page or the last answer, then work that is waiting in the shop (with its count), then
a few general ones that take turns by the hour. Nothing asked lately in the same chat is suggested again, and
every suggestion is a phrase ``assistant_shortcuts`` answers without AI.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, Payment, PaymentStatus, Ticket, TicketStatus, UserService
from app.services.assistant_cards import Card, CardKind
from app.services.assistant_queries import ToolScope, service_state_clause
from app.services.assistant_shortcuts import bare_phrase
from app.services.jalali_date import tehran_time
from app.services.numbers import to_fa_digits
from app.services.service_scope import shop_services_clause
from app.services.shop_scope import payment_shop_clause
from app.services.ticket_scope import ticket_shop_clause
from app.services.users_ops import DEFAULT_EXPIRE_DAYS

SHOWN = 4
MORNING_UNTIL = 12

EXPIRING, LOW_VOLUME = "سرویس‌های رو به پایان", "سرویس‌های کم‌حجم"
RECEIPTS, TICKETS = "رسیدهای منتظر", "تیکت‌های بی‌پاسخ"
TODAY, YESTERDAY, WEEK, MONTH = "فروش امروز", "فروش دیروز", "فروش این هفته", "فروش این ماه"
PLANS, TOP_PLANS, TOP_CUSTOMERS = "لیست پلن‌ها", "پرفروش‌ترین پلن‌ها", "بهترین مشتریان"
PANEL_USERS, RESELLERS, SETTINGS_ON = "کاربران پاسارگارد", "نماینده‌ها", "تنظیمات روشن"
NO_SERVICE, BLOCKED = "مشتریان بدون سرویس", "مشتریان مسدود"
HIS_SERVICES, HIS_ORDERS, HIS_PAYMENTS = "سرویس‌های این مشتری", "سفارش‌های این مشتری", "پرداخت‌های این مشتری"

_GENERAL = (TOP_PLANS, WEEK, PANEL_USERS, PLANS, TOP_CUSTOMERS, MONTH, NO_SERVICE, SETTINGS_ON, RESELLERS)
# The first part of the open page's address → what people ask there.
_BY_PAGE: dict[str, tuple[str, ...]] = {
    "plans": (PLANS, TOP_PLANS), "finance": (RECEIPTS, TODAY, MONTH), "tickets": (TICKETS,), "pg": (PANEL_USERS,),
    "resellers": (RESELLERS,), "users": (NO_SERVICE, BLOCKED, TOP_CUSTOMERS), "settings": (SETTINGS_ON,),
}
# What usually comes after an answer that showed such results.
_AFTER: dict[CardKind, tuple[str, ...]] = {
    CardKind.REPORT: (MONTH, TOP_PLANS, TOP_CUSTOMERS), CardKind.PLAN: (TOP_PLANS, MONTH),
    CardKind.SERVICE: (EXPIRING, LOW_VOLUME), CardKind.PAYMENT: (TODAY, TICKETS), CardKind.TICKET: (RECEIPTS,),
    CardKind.SETTING: (SETTINGS_ON,), CardKind.PANEL: (EXPIRING, LOW_VOLUME),
}


@dataclass(frozen=True, slots=True)
class Suggestion:
    """``label`` is what the person sees, ``text`` what is sent, ``count`` how much of it waits now."""

    label: str
    text: str
    count: int = 0


async def _waiting_work(session: AsyncSession, scope: ToolScope, now: datetime) -> list[Suggestion]:
    """What needs the shop's attention now, with counts, from one query."""
    receipts = select(func.count(Payment.id)).outerjoin(Order, Order.id == Payment.order_id).where(
        payment_shop_clause(scope.shop_id), Payment.status == PaymentStatus.PENDING.value, Payment.receipt_at.is_not(None)
    )
    tickets = select(func.count(Ticket.id)).where(ticket_shop_clause(scope.shop_id), Ticket.status == TicketStatus.OPEN.value)

    def services(state: str) -> Select[tuple[int]]:
        return (
            select(func.count(UserService.id)).join(BotUser, BotUser.id == UserService.bot_user_id)
            .where(
                shop_services_clause(scope.shop_id), UserService.is_cancelled.is_(False), BotUser.is_demo.is_(False),
                service_state_clause(state, DEFAULT_EXPIRE_DAYS, now),
            )
        )

    counts = (await session.execute(select(
        receipts.scalar_subquery(), tickets.scalar_subquery(), services("expiring").scalar_subquery(),
        services("volume_low").scalar_subquery(),
    ))).one()
    labels = (
        (RECEIPTS, "{} رسید منتظر"), (TICKETS, "{} تیکت بی‌پاسخ"), (EXPIRING, "{} سرویس رو به پایان"),
        (LOW_VOLUME, "{} سرویس کم‌حجم"),
    )
    return [
        Suggestion(label.format(to_fa_digits(count)), text, count)
        for (text, label), count in zip(labels, counts, strict=True) if count
    ]


def focused_customer(cards: Sequence[Card]) -> int:
    """The one customer an answer was about, or 0: then «این مشتری» has a meaning."""
    ids = {card.entity_id for card in cards if card.kind in (CardKind.CUSTOMER, CardKind.SERVICE)}
    return ids.pop() if len(ids) == 1 and any(card.kind is CardKind.CUSTOMER for card in cards) else 0


def _in_turn(items: Sequence[str], start: int) -> list[str]:
    at = start % len(items)
    return [*items[at:], *items[:at]]


def _pick(candidates: Iterable[Suggestion], asked: set[str]) -> list[Suggestion]:
    chosen: dict[str, Suggestion] = {}
    for candidate in candidates:
        key = bare_phrase(candidate.text)
        if key not in asked:
            chosen.setdefault(key, candidate)
    return list(chosen.values())[:SHOWN]


async def starters(session: AsyncSession, scope: ToolScope, *, page: str, has_customer: bool) -> list[Suggestion]:
    """What an empty chat offers: the open page's or customer's own question first, then the day's sales and waiting work."""
    counts = {item.text: item.count for item in await _waiting_work(session, scope, datetime.now(timezone.utc))}
    here = (HIS_SERVICES, HIS_ORDERS) if has_customer else _BY_PAGE.get(page, ())[:1]
    texts = [*here, TODAY, EXPIRING, RECEIPTS, TICKETS]
    return _pick([Suggestion(text, text, counts.get(text, 0)) for text in texts], set())


async def suggest(
    session: AsyncSession, scope: ToolScope, *, page: str, has_customer: bool, cards: Sequence[Card], asked: Sequence[str]
) -> list[Suggestion]:
    """Up to ``SHOWN`` suggestions; ``asked`` are this chat's latest questions and ``cards`` its last results."""
    now = datetime.now(timezone.utc)
    local = tehran_time(now)
    waiting = await _waiting_work(session, scope, now)
    counted = {suggestion.text: suggestion for suggestion in waiting}

    def as_suggestions(texts: Iterable[str]) -> list[Suggestion]:
        return [counted.get(text) or Suggestion(text, text) for text in texts]

    about_customer = (HIS_SERVICES, HIS_ORDERS, HIS_PAYMENTS) if has_customer else ()
    after = _AFTER.get(cards[0].kind, ()) if cards else ()
    here = _BY_PAGE.get(page, ())
    sales = YESTERDAY if local.hour < MORNING_UNTIL else TODAY
    general = _in_turn(_GENERAL, local.timetuple().tm_yday * 24 + local.hour + len(asked))
    return _pick(
        [
            *as_suggestions(about_customer[:2]), *as_suggestions(after[:2]), *as_suggestions(here[:2]), *waiting[:2],
            *as_suggestions([sales]), *waiting[2:], *as_suggestions([*about_customer[2:], *here[2:], *general]),
        ],
        {bare_phrase(text) for text in asked},
    )
