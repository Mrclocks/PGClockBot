"""Staff moving one customer's service to another plan: for free, from the customer's wallet or by an invoice.

It is the customer's own plan change and renewal, asked for by staff: the same prices, the same order, the same
delivery, retry and refund. Staff may use it whether or not the shop lets customers change plans themselves, and may
also start another plan at its renewal price, which is the only way to a smaller or cheaper one.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, Plan, UserService
from app.services.action_reasons import clean_reason
from app.services.bot_user_admin import customer_service_actions
from app.services.catalog_pricing import annotate_prices, sale_price
from app.services.customer_action_notices import NoticeTarget, notify_customers
from app.services.formatting import format_toman
from app.services.fresh_period import RESET_DENIED
from app.services.no_other_plan import NoOtherPlan, why_no_other_plan
from app.services.numbers import to_fa_digits
from app.services.orders import DeliveryOutcomeUnknown, cancel_order, get_catalog_plan, pay_with_wallet, renew_service_with_plan
from app.services.package_changes import WAY_RENEW
from app.services.plan_change_notes import WAY_DIFFERENCE, WAY_FRESH, WAYS
from app.services.platform_identity import deliverable_telegram_id, is_explicit_owner_staff
from app.services.renewal_carry import CARRY_TIME, CARRY_VOLUME, plan_carries
from app.services.renewal_category import is_other_category
from app.services.service_plan_change import (
    ChangeOffer,
    NoRunningPeriod,
    RunningPeriod,
    change_offers,
    create_change_order,
    read_running_period,
)
from app.services.service_renewals import (
    RenewalPendingReview,
    assert_service_may_renew,
    current_plan_of,
    load_renewal_choices,
)
from app.services.shop_wallet_adjust import wallet_adjust_shop
from app.services.staff_action_claims import ClaimedAction, UnknownOutcome, run_once
from app.services.staff_audit import actor_from_staff
from app.services.staff_plan_invoice import send_plan_invoice
from app.services.users import reset_shop_reseller_id, set_shop_reseller_id
from app.services.wallet import get_wallet_balance

logger = logging.getLogger(__name__)

ACTION = "service_plan_change"
PAY_INVOICE, PAY_WALLET, PAY_FREE = "invoice", "wallet", "free"
PAYMENTS = {PAY_INVOICE: "ارسال صورت‌حساب", PAY_WALLET: "کسر از کیف پول", PAY_FREE: "رایگان"}
STAFF_WAYS = (*WAYS, WAY_RENEW)

NO_RIGHT = "نقش پاسارگارد شما اجازهٔ تغییر سرویس را ندارد"
NO_WALLET_RIGHT = "دسترسی کم کردن از کیف پول مشتری ندارید"
NO_INVOICE = "برای این تغییر صورت‌حساب فرستاده نمی‌شود؛ روش دیگری انتخاب کنید"
WAY_CLOSED = "این تغییر دیگر ممکن نیست؛ دوباره انتخاب کنید"
NOT_APPLIED = "پاسارگارد این تغییر را انجام نداد؛ چیزی عوض نشد و پولی کم نشد. دوباره تلاش کنید"
ALREADY_DONE = "این درخواست قبلاً ثبت شده بود"


@dataclass(frozen=True, slots=True)
class StaffWay:
    """One way to a plan with its price for the customer and the payments staff may choose for it."""

    way: str
    amount: int
    title: str
    explanation: str
    payments: tuple[str, ...]
    rows: tuple[tuple[str, str], ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StaffPlan:
    plan: Plan
    ways: tuple[StaffWay, ...]

    def way(self, name: str) -> StaffWay | None:
        return next((one for one in self.ways if one.way == name), None)


@dataclass(frozen=True, slots=True)
class StaffChangeView:
    current: Plan | None
    wallet: int
    plans: list[StaffPlan] = field(default_factory=list)
    # Set only when there is no plan to move to.
    nothing: NoOtherPlan | None = None

    def plan(self, plan_id: int) -> StaffPlan | None:
        return next((one for one in self.plans if int(one.plan.id) == int(plan_id)), None)


@dataclass(frozen=True, slots=True)
class PlanChoice:
    """What staff picked, with the price their screen showed and the key that screen was given."""

    plan_id: int
    way: str
    payment: str
    amount: int
    request_key: str


def may_charge_wallet(staff: dict[str, Any], shop_id: int | None) -> bool:
    """Taking money from a customer needs the right to change the wallet by hand, in the shop that sold the service."""
    if shop_id is None:
        return is_explicit_owner_staff(staff)
    try:
        return wallet_adjust_shop(staff) == int(shop_id)
    except PermissionError:
        return False


def _payments(way: str, amount: int, *, customer: BotUser, may_charge: bool) -> tuple[str, ...]:
    if not amount:
        return (PAY_FREE,)
    # The price of a new period falls every day, so it cannot wait for an invoice to be paid.
    has_invoice = way != WAY_FRESH and deliverable_telegram_id(customer.telegram_id) is not None
    return (*((PAY_INVOICE,) if has_invoice else ()), *((PAY_WALLET,) if may_charge else ()), PAY_FREE)


def _renewal_text(current: Plan | None, plan: Plan) -> str:
    kept = [] if is_other_category(current, plan) else [
        word for kind, word in ((CARRY_TIME, "زمان"), (CARRY_VOLUME, "حجم")) if plan_carries(plan, kind)
    ]
    rest = f"{' و '.join(kept)} مانده به آن اضافه می‌شود." if kept else "زمان و حجم مانده منتقل نمی‌شود."
    return f"دورهٔ تازه با قیمت تمدید همین پلن شروع می‌شود. {rest}"


def _ways_to(
    plan: Plan, *, state: RunningPeriod | None, service: UserService, customer: BotUser, current: Plan | None,
    may_charge: bool,
) -> tuple[StaffWay, ...]:
    price = sale_price(plan)
    offers: tuple[ChangeOffer, ...] = change_offers(state, service, plan, price) if state is not None else ()
    ways = [
        StaffWay(
            one.way, one.amount, one.title, one.explanation,
            _payments(one.way, one.amount, customer=customer, may_charge=may_charge), tuple(one.rows), tuple(one.warnings),
        )
        for one in offers
    ]
    ways.append(StaffWay(
        WAY_RENEW, price, "تمدید با این پلن", _renewal_text(current, plan),
        _payments(WAY_RENEW, price, customer=customer, may_charge=may_charge),
    ))
    return tuple(ways)


async def staff_change_view(
    session: AsyncSession, staff: dict[str, Any], *, customer: BotUser, service: UserService, shop_id: int | None
) -> StaffChangeView:
    """Every other plan of the shop with its ways and prices; one read of the panel."""
    if not customer_service_actions(staff).get("update"):
        raise PermissionError(NO_RIGHT)
    await assert_service_may_renew(session, user_id=int(customer.id), service=service, shop_id=shop_id)
    try:
        state = await read_running_period(session, service=service, shop_id=shop_id)
    except NoRunningPeriod:
        state = None
    current = await current_plan_of(session, service)
    may_charge = may_charge_wallet(staff, shop_id)
    choices = await load_renewal_choices(session, service, shop_id=shop_id)
    others = [plan for plan in choices.options if current is None or int(plan.id) != int(current.id)]
    await annotate_prices(session, others, shop_id=shop_id)
    plans = [
        StaffPlan(plan, _ways_to(
            plan, state=state, service=service, customer=customer, current=current, may_charge=may_charge,
        ))
        for plan in others
    ]
    nothing = None if plans else await why_no_other_plan(session, current=current, shop_id=shop_id)
    return StaffChangeView(current, await get_wallet_balance(session, customer, shop_id=shop_id), plans, nothing)


def _assert_may(staff: dict[str, Any], choice: PlanChoice, *, customer: BotUser, shop_id: int | None) -> None:
    actions = customer_service_actions(staff)
    if not actions.get("update"):
        raise PermissionError(NO_RIGHT)
    if choice.way not in STAFF_WAYS or choice.payment not in PAYMENTS:
        raise ValueError(WAY_CLOSED)
    if choice.way != WAY_DIFFERENCE and not actions.get("reset_usage"):
        raise PermissionError(RESET_DENIED)
    if choice.payment == PAY_WALLET and not may_charge_wallet(staff, shop_id):
        raise PermissionError(NO_WALLET_RIGHT)
    if choice.payment == PAY_INVOICE and PAY_INVOICE not in _payments(
        choice.way, choice.amount, customer=customer, may_charge=False
    ):
        raise ValueError(NO_INVOICE)


def _order_key(choice: PlanChoice) -> str:
    """One order per screen and choice: another payment chosen on the same screen must not reuse the first order."""
    text = f"{choice.request_key}:{choice.plan_id}:{choice.way}:{choice.payment}"
    return hashlib.sha256(text.encode()).hexdigest()[:32]


async def _order_of(
    session: AsyncSession, choice: PlanChoice, *, customer: BotUser, service: UserService, shop_id: int | None
) -> Order:
    plan = await get_catalog_plan(session, choice.plan_id)
    if plan is None or (service.plan_id is not None and int(plan.id) == int(service.plan_id)):
        raise ValueError(WAY_CLOSED)
    is_free = choice.payment == PAY_FREE
    if choice.way == WAY_RENEW:
        return await renew_service_with_plan(
            session, user_id=int(customer.id), service=service, plan=plan, request_key=_order_key(choice),
            expected_price=choice.amount, free=is_free,
        )
    return await create_change_order(
        session, user_id=int(customer.id), service=service, plan=plan, way=choice.way, shop_id=shop_id,
        agreed_amount=choice.amount, request_key=_order_key(choice), by_staff=True, free=is_free,
    )


async def _drop_unpaid(session: AsyncSession, order: Order) -> bool:
    """Leave no open order the customer could pay, or take for free, later; False when it was not open."""
    try:
        await cancel_order(session, order, note="staff plan change refused")
    except ValueError:
        logger.info("refused plan change is already closed order=%s", order.id)
        return False
    return True


async def _pay(session: AsyncSession, order: Order, customer: BotUser) -> None:
    try:
        await pay_with_wallet(session, order, customer)
    except (RenewalPendingReview, DeliveryOutcomeUnknown) as exc:
        # The order stays paid and the retry job finishes it, so this must not be offered again.
        raise UnknownOutcome(str(exc)) from exc
    except Exception as exc:
        # The money is back and the order open again, whatever stopped the change.
        if not await _drop_unpaid(session, order):
            raise
        logger.warning("staff plan change refused order=%s", order.id, exc_info=True)
        raise ValueError(str(exc) if isinstance(exc, ValueError) else NOT_APPLIED) from None


async def change_customer_plan(
    session: AsyncSession, staff: dict[str, Any], *, customer: BotUser, service: UserService, shop_id: int | None,
    choice: PlanChoice, reason: str,
) -> str:
    """Do what staff chose, once per screen, tell the customer and return the sentence every screen shows."""
    _assert_may(staff, choice, customer=customer, shop_id=shop_id)
    why = clean_reason(reason)
    service_id = int(service.id)
    target = NoticeTarget(
        int(customer.id), int(customer.telegram_id or 0), shop_id, service.pg_username or "", service_id
    )
    said: list[str] = []

    async def work() -> None:
        order = await _order_of(session, choice, customer=customer, service=service, shop_id=shop_id)
        amount, order_id = int(order.amount), int(order.id)
        plan_name = str((await session.get(Plan, choice.plan_id)).name)
        if choice.payment == PAY_INVOICE:
            said.append(await send_plan_invoice(session, order, customer=customer, plan_name=plan_name, reason=why))
            return
        await _pay(session, order, customer)
        paid = f" و {format_toman(amount)} از کیف پول کم شد" if amount else ""
        said.append(to_fa_digits(f"پلن به «{plan_name}» عوض شد{paid} (سفارش #{order_id})"))

    token = set_shop_reseller_id(shop_id)
    try:
        is_done = await run_once(
            session, actor_from_staff(staff, shop_id=shop_id),
            ClaimedAction(ACTION, "service", service_id, why, choice.amount if choice.payment != PAY_FREE else 0),
            request_key=choice.request_key, work=work,
        )
    finally:
        reset_shop_reseller_id(token)
    if not is_done:
        return ALREADY_DONE
    if choice.payment != PAY_INVOICE:
        await notify_customers(session, [target], action=ACTION, reason=why)
    return said[0]


__all__ = [
    "ACTION", "ALREADY_DONE", "NO_INVOICE", "NO_RIGHT", "NO_WALLET_RIGHT", "NOT_APPLIED", "PAYMENTS", "PAY_FREE", "PAY_INVOICE",
    "PAY_WALLET", "STAFF_WAYS", "WAY_CLOSED", "PlanChoice", "StaffChangeView", "StaffPlan", "StaffWay",
    "change_customer_plan", "may_charge_wallet", "staff_change_view",
]
