"""What a customer sees of cashback in one shop: the offers running now and their own pending cashback.

Read only. Offers come from the shop's enabled rules that are inside their dates; amounts stay integers
in the configured currency unit, and the client formats them. Pending grants are the customer's own in
this shop, newest first and bounded.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CashbackGrant, CashbackRule
from app.services.cashback import (
    BPS,
    EVENT_ADDON,
    EVENT_NEW,
    EVENT_RENEW,
    EVENT_TOPUP,
    GIFT_MODES,
    MODE_SERVICE,
    GrantStatus,
    active_rules,
    cashback_enabled,
    grant_label,
)
from app.services.numbers import to_fa_digits
from app.services.referral_gift_settings import KIND_UNITS

SERVICE_GIFT_LABEL = "یک سرویس"

PENDING_LIMIT = 5
OFFER_LIMIT = 5
EVENT_WORDS = {EVENT_NEW: "خرید", EVENT_RENEW: "تمدید", EVENT_ADDON: "افزایش حجم و زمان", EVENT_TOPUP: "شارژ کیف پول"}


@dataclass(frozen=True, slots=True)
class CashbackOffer:
    name: str
    percent: float | None  # percent of the price, when the rule is a percentage
    fixed_amount: int | None
    max_per_order: int | None
    min_order_amount: int
    events: tuple[str, ...]  # Persian words, in a fixed order
    first_purchase_only: bool
    ends_at: datetime | None
    gift: str | None = None  # «۵ گیگابایت» or «یک سرویس» when the rule gives a gift instead of money


@dataclass(frozen=True, slots=True)
class PendingCashback:
    amount: int
    available_at: datetime
    label: str


@dataclass(frozen=True, slots=True)
class CustomerCashback:
    enabled: bool
    offers: tuple[CashbackOffer, ...] = ()
    pending: tuple[PendingCashback, ...] = ()
    pending_total: int = 0


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _running(rule: CashbackRule, now: datetime) -> bool:
    starts, ends = _aware(rule.starts_at), _aware(rule.ends_at)
    return (starts is None or starts <= now) and (ends is None or now < ends)


def _offer(rule: CashbackRule) -> CashbackOffer:
    raw_events = {part.strip() for part in (rule.events or "").split(",") if part.strip()}
    if rule.mode in GIFT_MODES:
        return CashbackOffer(
            name=rule.name, percent=None, fixed_amount=None, max_per_order=None,
            min_order_amount=max(0, int(rule.min_order_amount or 0)),
            events=tuple(word for event, word in EVENT_WORDS.items() if event in raw_events),
            first_purchase_only=bool(rule.first_purchase_only), ends_at=_aware(rule.ends_at),
            gift=SERVICE_GIFT_LABEL if rule.mode == MODE_SERVICE
            else f"{to_fa_digits(max(0, int(rule.gift_amount or 0)))} {KIND_UNITS[rule.mode]}",
        )
    fixed = rule.mode == "fixed"
    return CashbackOffer(
        name=rule.name,
        percent=None if fixed else max(0, min(int(rule.percent_bps or 0), BPS)) * 100 / BPS,
        fixed_amount=max(0, int(rule.fixed_amount or 0)) if fixed else None,
        max_per_order=None if rule.max_per_order is None else max(0, int(rule.max_per_order)),
        min_order_amount=max(0, int(rule.min_order_amount or 0)),
        events=tuple(word for event, word in EVENT_WORDS.items() if event in raw_events),
        first_purchase_only=bool(rule.first_purchase_only),
        ends_at=_aware(rule.ends_at),
    )


async def _pending(session: AsyncSession, user_id: int, shop_id: int | None) -> tuple[list[PendingCashback], int]:
    mine = (
        CashbackGrant.user_id == int(user_id),
        CashbackGrant.shop_id.is_(None) if shop_id is None else CashbackGrant.shop_id == int(shop_id),
        CashbackGrant.status == GrantStatus.PENDING.value,
    )
    total = await session.scalar(select(func.coalesce(func.sum(CashbackGrant.amount), 0)).where(*mine))
    rows = await session.scalars(
        select(CashbackGrant).where(*mine).order_by(CashbackGrant.available_at, CashbackGrant.id).limit(PENDING_LIMIT)
    )
    items = [PendingCashback(int(g.amount), _aware(g.available_at), grant_label(g)) for g in rows]
    return items, int(total or 0)


async def customer_cashback(
    session: AsyncSession, user_id: int, *, shop_id: int | None, now: datetime | None = None
) -> CustomerCashback:
    """The shop's running offers and this customer's pending cashback; nothing while cashback is off."""
    if not await cashback_enabled(session, shop_id):
        return CustomerCashback(enabled=False)
    moment = now or datetime.now(timezone.utc)
    offers = tuple(_offer(r) for r in await active_rules(session, shop_id) if _running(r, moment))[:OFFER_LIMIT]
    pending, total = await _pending(session, user_id, shop_id)
    return CustomerCashback(enabled=True, offers=offers, pending=tuple(pending), pending_total=total)
