"""Move a customer's service to a dearer plan before its period ends.

Two ways, priced here and nowhere else:

* ``difference``: the end date and the usage stay; the volume and the device limit of the new plan are
  added. The price is what the new plan costs above the one the period was bought with.
* ``fresh``: a new period of the new plan starts now. What is left of the current one is taken off the
  price, by the smaller of the time left and the volume left, and nothing else is carried.

The order is a renewal order (``plan_change_notes``), so it is paid, delivered once, retried and refunded
like one. The period it was priced for is frozen on it: when the service was renewed, changed or ended in
the meantime it is not applied. Whole days and whole percents are counted, so the price a page shows is
the price that is charged.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from fractions import Fraction
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, OrderStatus, Plan, ServiceAutomation, UserService
from app.services import orders, pasarguard
from app.services.cancellation_refund import PeriodPlan, period_payment, period_plan, remaining_share
from app.services.catalog_pricing import quote_product
from app.services.formatting import format_number
from app.services.numbers import to_fa_digits
from app.services.panel_identity import for_service
from app.services.plan_change_notes import (
    DIFFERENCE_TERMS_VERSION,
    WAY_DIFFERENCE,
    WAY_FRESH,
    WAYS,
    change_note,
    change_way,
)
from app.services.plan_change_settings import allows_plan_change
from app.services.plan_change_terms import PERIOD_ENDED, change_result, checked_info, live_expire
from app.services.plan_hwid import renewal_device_summary, terms_hwid_limit
from app.services.purchase_requests import parse_purchase_key
from app.services.renewal_category import is_other_category
from app.services.service_renewals import (
    PANEL_DOWN,
    PANEL_ERRORS,
    assert_service_may_renew,
    calculate_renewal,
    load_renewal_choices,
    renewal_terms,
    validate_renewal_selection,
)
from app.services.switched_off import assert_service_switched_on
from app.services.users import get_all_settings

DAY = 86400
CHANGE_OFF = "تغییر پلن وسط دوره در این فروشگاه فعال نیست"
NOT_CHANGEABLE = "تغییر پلن این سرویس وسط دوره ممکن نیست؛ هنگام تمدید می‌توانید پلن دیگری انتخاب کنید."
PERIOD_ENDING = "کمتر از یک روز از این سرویس مانده است؛ آن را با پلن دلخواه تمدید کنید."
PERIOD_CHANGED = "این سرویس بعد از ثبت سفارش تغییر کرده است؛ تغییر پلن را دوباره انتخاب کنید."
PRICE_CHANGED = "مبلغ تغییر پلن عوض شده است؛ دوباره انتخاب کنید."
NOTHING_DEARER = "پلن گران‌تری برای این سرویس نیست؛ وسط دوره فقط می‌توانید به پلن گران‌تر بروید."
NOT_THIS_PERIOD = "وسط این دوره نمی‌توانید به پلن دیگری بروید؛ هنگام تمدید می‌توانید پلن دیگری انتخاب کنید."
INVALID_KEY = "شناسهٔ درخواست تغییر پلن نامعتبر است"


class NoRunningPeriod(ValueError):
    """Nothing can be changed inside this period; the service can still be renewed onto another plan."""


@dataclass(frozen=True, slots=True)
class ChangeOffer:
    way: str
    amount: int
    # Added to the plan's own renewal terms when the order is made.
    terms: dict[str, Any]
    rows: list[tuple[str, str]]
    warnings: list[str]
    # ``fresh`` only: what the rest of the current period is worth.
    credit: int = 0
    # ``difference`` only: more than one period of an unlimited plan is ahead and the price covers it.
    scaled_days: int = 0

    @property
    def title(self) -> str:
        return "تا پایان همین دوره" if self.way == WAY_DIFFERENCE else "شروع دورهٔ تازه از امروز"

    @property
    def explanation(self) -> str:
        """What is paid for and what happens, the same words in the bot and the Mini App."""
        if self.way == WAY_FRESH:
            text = f"زمان و حجم مانده منتقل نمی‌شود؛ {format_number(self.credit)} تومان بابت آن کم شده است."
        elif self.scaled_days:
            text = f"تاریخ پایان همان می‌ماند. مبلغ برای همهٔ {self.scaled_days} روز مانده است."
        else:
            text = "فقط تفاوت دو پلن را می‌پردازید و تاریخ پایان همان می‌ماند."
        return to_fa_digits(text)


@dataclass(frozen=True, slots=True)
class PlanOffers:
    plan: Plan
    offers: tuple[ChangeOffer, ...]

    def offer(self, way: str) -> ChangeOffer | None:
        return next((offer for offer in self.offers if offer.way == way), None)


@dataclass(frozen=True, slots=True)
class RunningPeriod:
    """The period a change starts from, read once per screen."""

    period: PeriodPlan
    plan: Plan
    # What the current plan is worth: never more than it was sold for, nor than it costs now.
    held_price: int
    paid: int
    started_at: datetime | None
    info: dict[str, Any]
    now: int

    @property
    def expire(self) -> int | None:
        return live_expire(self.info)

    @property
    def base(self) -> dict[str, int]:
        return {"plan_id": self.period.plan_id, "order_id": self.period.order_id}


@dataclass(frozen=True, slots=True)
class ChangeView:
    current: Plan
    plans: list[PlanOffers] = field(default_factory=list)
    # Why there is no plan to move to; "" when there is one.
    nothing: str = ""


async def may_change_plan(session: AsyncSession, service: UserService, ui: Mapping[str, Any]) -> bool:
    """Whether to show the entry: the shop allows it and the period was bought here. Reads no panel."""
    if not allows_plan_change(ui) or not service.pg_user_id or (service.remark or "").strip() == "linked":
        return False
    if service.is_cancelled or service.cancellation_pending or service.panel_missing_at is not None:
        return False
    ends = service.quota_expire_at
    if ends is not None and (ends if ends.tzinfo else ends.replace(tzinfo=timezone.utc)) <= datetime.now(timezone.utc):
        return False
    period = await period_plan(session, service)
    return period is not None and service.plan_id is not None and period.plan_id == int(service.plan_id)


async def _live_info(session: AsyncSession, service: UserService, shop_id: int | None) -> dict[str, Any]:
    try:
        pg = await pasarguard.get_pg_for_reseller(session, shop_id) if shop_id else pasarguard.get_pg()
        return await for_service(pg, service).get_user_by_id(int(service.pg_user_id))
    except PANEL_ERRORS as exc:
        raise ValueError(PANEL_DOWN) from exc


async def _bought_period(session: AsyncSession, service: UserService) -> PeriodPlan:
    period = await period_plan(session, service)
    if period is None or service.plan_id is None or period.plan_id != int(service.plan_id):
        raise NoRunningPeriod(NOT_CHANGEABLE)
    return period


async def read_running_period(
    session: AsyncSession, *, service: UserService, shop_id: int | None, now: int | None = None
) -> RunningPeriod:
    """The current period with its live panel numbers; ``ValueError`` when nothing can be changed in it."""
    period = await _bought_period(session, service)
    plan = await session.get(Plan, period.plan_id)
    if plan is None or plan.is_trial or plan.owner_reseller_id != shop_id:
        raise NoRunningPeriod(NOT_CHANGEABLE)
    quote = await quote_product(session, plan, shop_id=shop_id)
    payment = await period_payment(session, service)
    info = await _live_info(session, service, shop_id)
    assert_service_switched_on(info)
    info = checked_info(info)
    now = int(time.time()) if now is None else int(now)
    expire = live_expire(info)
    if expire is not None and expire <= now:
        raise NoRunningPeriod(PERIOD_ENDED)
    if expire is not None and expire - now < DAY:
        raise NoRunningPeriod(PERIOD_ENDING)
    listed_now = quote.price if quote.original_price is None else quote.original_price
    return RunningPeriod(
        period=period, plan=plan, held_price=min(period.list_price, listed_now), paid=payment.amount,
        started_at=payment.started_at, info=info, now=now,
    )


def _raises_devices(state: RunningPeriod, terms: dict) -> bool | None:
    """Whether the plan raises the live device limit; None when it would lower it."""
    _rows, lowered = renewal_device_summary(state.info.get("hwid_limit"), terms)
    if lowered:
        return None
    wanted = terms_hwid_limit(terms)
    return wanted is not None and wanted != state.info.get("hwid_limit")


def _added_bytes(state: RunningPeriod, terms: dict) -> int | None:
    """Volume the plan adds; None for unlimited. Negative when it has less than the current one."""
    if terms["volume_bytes"] is None:
        return None
    sold = max(int(renewal_terms(state.plan)["volume_bytes"] or 0), int(state.period.volume_bytes or 0))
    return int(terms["volume_bytes"]) - sold


def _is_larger(state: RunningPeriod, terms: dict, added: int | None) -> bool:
    """Whether the plan gives more volume or devices and less of neither."""
    is_limited = bool(int(state.info["data_limit"] or 0))
    if added is not None and (added < 0 or not is_limited or not renewal_terms(state.plan)["volume_bytes"]):
        return False
    raises_devices = _raises_devices(state, terms)
    raises_volume = is_limited if added is None else added > 0
    return raises_devices is not None and (raises_volume or raises_devices)


def _difference_offer(state: RunningPeriod, terms: dict, price: int) -> ChangeOffer | None:
    duration = int(terms["duration_seconds"])
    if duration != int(renewal_terms(state.plan)["duration_seconds"]) or price <= state.held_price:
        return None
    added = _added_bytes(state, terms)
    if not _is_larger(state, terms, added):
        return None
    amount, scaled_days = price - state.held_price, 0
    if added is None and duration and state.expire is not None and state.expire - state.now > duration:
        # Unlimited volume is sold by time, so a longer rest than one period costs more.
        scaled_days = -(-(state.expire - state.now) // DAY)
        amount = -(-amount * scaled_days * DAY // duration)
    frozen = {
        "version": DIFFERENCE_TERMS_VERSION, "way": WAY_DIFFERENCE, "added_bytes": added, "base": state.base,
        "previous_limit": int(state.info["data_limit"] or 0),
    }
    result = change_result(state.info, {**terms, **frozen}, now=state.now)
    return ChangeOffer(
        WAY_DIFFERENCE, amount, frozen, result["rows"], result["warnings"], scaled_days=scaled_days,
    )


def _whole_share(state: RunningPeriod, service: UserService) -> Fraction:
    """The part of the period that is left, in whole days and whole percents of volume."""
    now = datetime.fromtimestamp(state.now, timezone.utc)
    share = Fraction(int(remaining_share(state.info, service, state.started_at, now) * 100), 100)
    if state.expire is None or state.started_at is None:
        return share
    days = Fraction((state.expire - state.now) // DAY, max(1, -(-(state.expire - int(state.started_at.timestamp())) // DAY)))
    return min(share, days)


def _fresh_offer(state: RunningPeriod, service: UserService, terms: dict, price: int) -> ChangeOffer | None:
    current = renewal_terms(state.plan)
    # A plan without an end and without a volume cap is never used up, so its rest has no value to give.
    never_ends = state.expire is None and not int(state.info["data_limit"] or 0)
    if not terms["duration_seconds"] or not current["duration_seconds"] or never_ends or price <= state.held_price:
        return None
    credit = int(state.paid * _whole_share(state, service))
    if credit <= 0 or credit >= price:
        return None
    frozen = {
        "way": WAY_FRESH, "carry_volume": False, "carry_time": False, "carry_remaining": False,
        "credit": credit, "base": state.base,
    }
    result = calculate_renewal(state.info, {**terms, **frozen}, now=state.now)
    # The rest is paid back through the price, so the renewal's own «it is lost» warning would be wrong.
    _rows, device_warnings = renewal_device_summary(state.info.get("hwid_limit"), terms)
    rows = [row for row in result["rows"] if row[0] not in {"حجم مانده", "زمان مانده", "حجم پلن", "زمان پلن"}]
    return ChangeOffer(WAY_FRESH, price - credit, frozen, rows, device_warnings, credit=credit)


def change_offers(state: RunningPeriod, service: UserService, plan: Plan, price: int) -> tuple[ChangeOffer, ...]:
    """The ways to move to ``plan`` for its current ``price``; empty when it is not a dearer, larger plan."""
    if int(plan.id) == int(state.plan.id) or plan.is_trial:
        return ()
    terms = renewal_terms(plan)
    offers = [_fresh_offer(state, service, terms, price)]
    if not is_other_category(state.plan, plan):
        offers.insert(0, _difference_offer(state, terms, price))
    return tuple(offer for offer in offers if offer is not None)


async def change_view(session: AsyncSession, *, user_id: int, service: UserService, shop_id: int | None) -> ChangeView:
    """Every plan the service can move to now, with its prices; one read of the panel."""
    if not allows_plan_change(await get_all_settings(session, reseller_id=shop_id)):
        raise ValueError(CHANGE_OFF)
    await assert_service_may_renew(session, user_id=user_id, service=service, shop_id=shop_id)
    state = await read_running_period(session, service=service, shop_id=shop_id)
    choices = await load_renewal_choices(session, service, shop_id=shop_id)
    plans, has_dearer = [], False
    for plan in choices.options:
        price = (await quote_product(session, plan, shop_id=shop_id)).price
        has_dearer = has_dearer or (int(plan.id) != int(state.plan.id) and price > state.held_price)
        if offers := change_offers(state, service, plan, price):
            plans.append(PlanOffers(plan, offers))
    nothing = "" if plans else NOT_THIS_PERIOD if has_dearer else NOTHING_DEARER
    return ChangeView(state.plan, plans, nothing)


async def auto_renew_note(session: AsyncSession, service: UserService, plan: Plan) -> str | None:
    """What automatic renewal will do after the change: it keeps the plan the customer agreed to."""
    row = await session.get(ServiceAutomation, int(service.id))
    if row is None or not row.renew_enabled or not row.renew_plan_id or int(row.renew_plan_id) == int(plan.id):
        return None
    kept = await session.get(Plan, int(row.renew_plan_id))
    return f"تمدید خودکار این سرویس همچنان با پلن «{kept.name}» انجام می‌شود." if kept is not None else None


async def _made_before(session: AsyncSession, key: str, order: Order) -> Order | None:
    """The order an earlier request with this key made; refuses a key of another purchase."""
    made = await session.scalar(select(Order).where(Order.renewal_request_key == key))
    if made is None:
        return None
    if any(getattr(made, name) != getattr(order, name) for name in ("user_id", "service_id", "plan_id", "reseller_id", "note")):
        raise ValueError(INVALID_KEY)
    return made


async def create_change_order(
    session: AsyncSession, *, user_id: int, service: UserService, plan: Plan, way: str, shop_id: int | None,
    agreed_amount: int, request_key: str, by_staff: bool = False, free: bool = False,
) -> Order:
    """The unpaid order of one change, made once per ``request_key`` and only at the price that was shown.

    ``by_staff`` works in a shop that does not let customers do this; ``free`` asks no money for it.
    """
    key = parse_purchase_key(request_key)
    if key is None or way not in WAYS:
        raise ValueError(INVALID_KEY)
    order = Order(
        user_id=int(user_id), plan_id=int(plan.id), status=OrderStatus.PENDING.value,
        note=change_note(int(service.id), way), service_id=int(service.id), reseller_id=shop_id,
        renewal_request_key=key,
    )
    made = await _made_before(session, key, order)
    if made is not None:
        return made
    if not by_staff and not allows_plan_change(await get_all_settings(session, reseller_id=shop_id)):
        raise ValueError(CHANGE_OFF)
    plan_terms = await validate_renewal_selection(session, user_id=user_id, service=service, plan=plan, shop_id=shop_id)
    state = await read_running_period(session, service=service, shop_id=shop_id)
    price = (await quote_product(session, plan, shop_id=shop_id)).price
    offer = PlanOffers(plan, change_offers(state, service, plan, price)).offer(way)
    if offer is None:
        raise ValueError(NOT_CHANGEABLE)
    if type(agreed_amount) is not int or offer.amount != agreed_amount:
        raise ValueError(PRICE_CHANGED)
    terms = {**plan_terms, **offer.terms}
    if shop_id is not None:
        await orders.assert_shop_can_renew(session, int(shop_id), service, terms)
    order.amount, order.renewal_snapshot = 0 if free else offer.amount, json.dumps(terms)
    try:
        async with session.begin_nested():
            session.add(order)
            await session.flush()
    except IntegrityError:
        made = await _made_before(session, key, order)
        if made is None:
            raise
        return made
    await session.commit()
    await session.refresh(order)
    return order


async def assert_same_period(session: AsyncSession, service: UserService, terms: Mapping[str, Any]) -> None:
    """Refuse an order priced for a period that has since been renewed or changed."""
    await session.refresh(service, ["plan_id"])
    period = await period_plan(session, service)
    base = terms.get("base")
    if period is None or period.plan_id != service.plan_id or base != {
        "plan_id": period.plan_id, "order_id": period.order_id,
    }:
        raise ValueError(PERIOD_CHANGED)


async def assert_change_payable(session: AsyncSession, order: Order) -> None:
    """Checked right before money is taken: the period still runs and the credit is still there."""
    service = await session.get(UserService, order.service_id) if order.service_id else None
    terms = json.loads(order.renewal_snapshot) if order.renewal_snapshot else None
    if service is None or not terms:
        raise ValueError(NOT_CHANGEABLE)
    if terms.get("target"):
        return
    await assert_service_may_renew(session, user_id=int(order.user_id), service=service, shop_id=order.reseller_id)
    await assert_same_period(session, service, terms)
    state = await read_running_period(session, service=service, shop_id=order.reseller_id)
    if change_way(order.note) == WAY_FRESH and int(state.paid * _whole_share(state, service)) < int(terms["credit"]):
        raise ValueError(PRICE_CHANGED)
