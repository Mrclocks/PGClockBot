"""A customer's reservation of one plan for after the service runs out: offer, payment and refund.

The plan is paid from the shop's wallet when it is reserved, at the price and terms of that moment;
the terms are frozen on the row and later written to a renewal order (service_reservation_runner).
A plan of the service's own category renews it as a renewal would. A plan of another category,
where the shop allows it, starts the service afresh on the new plan's panel groups: nothing carries.

A reservation and automatic renewal never run on one service together. Both take the automation
lock before they change anything, and each refuses while the other is on. At most one reservation
is open per service (partial unique index). A refund claims ``reserved`` -> ``cancelled`` with one
conditional UPDATE in the same commit as the wallet credit, so it cannot run twice or race the
activation, which claims the same row.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Plan, ServiceReservation, UserService
from app.services.account_hold_guard import is_service_held
from app.services.catalog_pricing import PriceQuote, assert_expected_price, quote_product, sale_price
from app.services.customer_notice_queue import add_notice
from app.services.discount_checkout import CodeError, assert_code_attempts_left, clean_code, record_code_failure
from app.services.orders import list_active_plans
from app.services.panel_identity import for_service
from app.services.pasarguard import get_pg, get_pg_for_reseller
from app.services.plan_panel_groups import plan_has_pg_link, plan_target_group_ids, plan_uses_panel_groups
from app.services.renewal_category import OWN_CATEGORY_ONLY, may_renew_onto
from app.services.auto_renew_settings import offered_actions
from app.services.service_automation import (
    Switches,
    claim_automation,
    exhausted_dimensions,
    get_automation,
    owned_automation_service,
    release_automation,
    shop_offered_actions,
)
from app.services.service_freeze_guard import is_frozen
from app.services.service_renewals import (
    PANEL_DOWN,
    PANEL_ERRORS,
    SERVICE_REMOVED_FROM_PANEL,
    current_plan_of,
    other_category_terms,
    renewal_terms,
)
from app.services.service_reservation_discounts import HeldCode, hold_code, preview_code, release_held_code
from app.services.service_reservation_guard import has_open_reservation
from app.services.service_reservation_settings import (
    CLOSED_BY_CUSTOMER,
    CLOSED_BY_STAFF,
    CLOSED_LABELS,
    NOTICE_REFUNDED,
    NOTICE_RESERVED,
    OPEN_STATUSES,
    STATUS_CANCELLED,
    STATUS_LABELS,
    STATUS_RESERVED,
    ReservationPolicy,
    reservation_policy,
)
from app.services.service_scope import service_shop_id
from app.services.users import on
from app.services.wallet import credit_wallet, debit_wallet

logger = logging.getLogger(__name__)

NOT_OFFERED = "رزرو پلن برای این سرویس فعال نیست"
AUTOMATION_ON = "تمدید خودکار این سرویس روشن است؛ برای رزرو پلن، اول تمدید خودکار را خاموش کنید."
ALREADY_RESERVED = "این سرویس یک پلن رزروشده دارد؛ برای تغییر، اول رزرو فعلی را لغو کنید."
BUSY = "عملیات دیگری روی این سرویس در حال انجام است؛ کمی بعد دوباره تلاش کنید."
REVIEW_PENDING = "سفارش خودکار قبلی این سرویس نیاز به بررسی دارد؛ تا تعیین تکلیف، رزرو ممکن نیست."
NOTHING_IN_CATEGORY = "رزرو فقط با پلن‌های دستهٔ همین سرویس است و الان پلنی از آن دسته برای رزرو نیست."
NOTHING_TO_RESERVE = "فروشگاه الان پلنی برای رزرو این سرویس نگذاشته است."
PLAN_UNAVAILABLE = "این پلن برای رزرو در دسترس نیست"
OTHER_CATEGORY_UNSUPPORTED = "این پلن گروه مشخصی در پنل ندارد و برای رزرو از دستهٔ دیگر قابل انتخاب نیست."
SERVICE_ENDED = "حجم یا زمان این سرویس همین حالا تمام شده است؛ به‌جای رزرو از «تمدید» استفاده کنید."
SERVICE_DISABLED = "این سرویس غیرفعال است و رزرو برای آن ممکن نیست."
NEVER_ENDS = "حجم و زمان این سرویس نامحدود است و پلن رزروی هرگز فعال نمی‌شود."
CODES_OFF = "کد تخفیف غیرفعال است"
NOT_FOUND = "رزرو فعالی برای این سرویس نیست"
CANNOT_CANCEL = "این رزرو در حال فعال‌سازی است و دیگر لغو نمی‌شود."
FROZEN_OR_HELD = "این سرویس متوقف است؛ پس از ادامهٔ سرویس دوباره تلاش کنید."
OTHER_CATEGORY_WARNING = (
    "این پلن از دستهٔ دیگری است: با فعال شدن، سرویس با پلن جدید از نو شروع می‌شود "
    "و حجم و زمان باقی‌ماندهٔ فعلی منتقل نمی‌شود."
)
STAFF_LIST_LIMIT = 50


@dataclass(slots=True)
class ReservationChoice:
    plan_id: int
    name: str
    price: int
    category_id: int | None
    other_category: bool
    button_style: str | None = None


@dataclass(slots=True)
class ReservationScreen:
    """What the service's «رزرو پلن» screen shows: the open reservation, why none can be made, or the plans."""

    service_id: int
    service_name: str
    reservation: ServiceReservation | None = None
    blocked_reason: str | None = None
    choices: list[ReservationChoice] = field(default_factory=list)
    # Why ``choices`` is empty although nothing blocks a reservation.
    empty_reason: str = ""


def reservation_payload(row: ServiceReservation) -> dict[str, Any]:
    """The fields the customer sees of a reservation (bot, Mini App)."""
    return {
        "id": int(row.id),
        "plan_name": row.plan_name,
        "amount": int(row.amount),
        "discount": int(row.discount_amount or 0),
        "discount_code": row.discount_code or "",
        "status": row.status,
        "status_label": STATUS_LABELS.get(row.status, row.status),
        "other_category": bool(row.other_category),
        "can_cancel": row.status == STATUS_RESERVED,
    }


async def open_reservation(session: AsyncSession, service_id: int) -> ServiceReservation | None:
    return await session.scalar(
        select(ServiceReservation)
        .where(ServiceReservation.service_id == int(service_id), ServiceReservation.status.in_(OPEN_STATUSES))
        .limit(1)
    )


def shows_reservation_button(service: UserService, ui: dict) -> bool:
    """Cheap check for the service card: the shop offers it and the service can still be renewed."""
    if not reservation_policy(ui).enabled:
        return False
    if service.is_cancelled or service.cancellation_pending or not service.pg_user_id:
        return False
    return (service.remark or "").strip() != "linked"


async def reservation_screen(
    session: AsyncSession, user: BotUser, service_id: int, *, ui: dict
) -> ReservationScreen:
    policy = reservation_policy(ui)
    if not policy.enabled:
        raise ValueError(NOT_OFFERED)
    service = await owned_automation_service(session, user, service_id)
    screen = ReservationScreen(service_id=int(service.id), service_name=str(service.pg_username or ""))
    screen.reservation = await open_reservation(session, service.id)
    if screen.reservation is not None:
        return screen
    row = await get_automation(session, service)
    if Switches.of(row, offered_actions(ui)).any():
        screen.blocked_reason = AUTOMATION_ON
    elif row.needs_review or row.pending_order_id:
        screen.blocked_reason = REVIEW_PENDING
    else:
        screen.choices = await reservable_choices(session, service, policy)
        if not screen.choices:
            screen.empty_reason = await _why_nothing_to_reserve(session, service, policy)
    await session.commit()
    return screen


@dataclass(frozen=True, slots=True)
class ReservationQuote:
    """One plan's price with a code: what the confirm step shows and paying checks again."""

    choice: ReservationChoice
    code: str
    discount: int

    @property
    def total(self) -> int:
        return max(0, self.choice.price - self.discount)


def codes_offered(ui: dict) -> bool:
    """Whether the shop takes discount codes at checkout (the same switch as a purchase)."""
    return on(ui.get("pay_discount_enabled", "1"))


async def quote_with_code(
    session: AsyncSession, user: BotUser, service_id: int, plan_id: int, *, ui: dict, code: object
) -> ReservationQuote:
    """The plan's price with ``code``, without taking the code; a refused code counts as a failed attempt."""
    if not codes_offered(ui):
        raise ValueError(CODES_OFF)
    clean = clean_code(code)
    assert_code_attempts_left(int(user.id))
    screen = await reservation_screen(session, user, service_id, ui=ui)
    choice = next((c for c in screen.choices if c.plan_id == int(plan_id)), None)
    if choice is None:
        raise ValueError(screen.blocked_reason or PLAN_UNAVAILABLE)
    service, plan = await session.get(UserService, screen.service_id), await session.get(Plan, choice.plan_id)
    shop_id = await service_shop_id(session, service)
    try:
        held = await preview_code(
            session, user_id=int(user.id), shop_id=shop_id, service_id=screen.service_id, plan=plan,
            price=choice.price, code=clean,
        )
    except ValueError as exc:
        record_code_failure(int(user.id))
        raise CodeError(str(exc)) from exc
    # Nothing was changed; this only ends the transaction and its row locks.
    await session.commit()
    return ReservationQuote(choice=choice, code=held.code, discount=held.amount)


async def reservable_choices(
    session: AsyncSession, service: UserService, policy: ReservationPolicy
) -> list[ReservationChoice]:
    """The shop's plans this service may reserve, each with its current price and whether it changes category."""
    shop_id = await service_shop_id(session, service)
    current = await current_plan_of(session, service)
    choices = []
    for plan in await list_active_plans(session, include_trial=False, reseller_id=shop_id):
        other = _is_other_category(current, plan)
        if _plan_refusal(plan, policy, other_category=other) is None:
            choices.append(ReservationChoice(
                plan_id=int(plan.id), name=str(plan.name), price=sale_price(plan),
                category_id=int(plan.category_id) if plan.category_id is not None else None, other_category=other,
                button_style=plan.button_style,
            ))
    return choices


async def _why_nothing_to_reserve(session: AsyncSession, service: UserService, policy: ReservationPolicy) -> str:
    """The words for a customer whose service has no plan to reserve."""
    shop_id, current = await service_shop_id(session, service), await current_plan_of(session, service)
    plans = await list_active_plans(session, include_trial=False, reseller_id=shop_id)
    is_category = any(
        _plan_refusal(plan, policy, other_category=_is_other_category(current, plan)) == OWN_CATEGORY_ONLY for plan in plans
    )
    return NOTHING_IN_CATEGORY if is_category else NOTHING_TO_RESERVE


def _is_other_category(current: Plan | None, plan: Plan) -> bool:
    # A service with no category to keep renews onto any plan without moving groups, as a renewal does.
    return not may_renew_onto(current, plan)


def _plan_refusal(plan: Plan, policy: ReservationPolicy, *, other_category: bool) -> str | None:
    """Why ``plan`` cannot be reserved, or None."""
    if not plan.is_active or plan.is_trial or int(plan.price) < 0 or not policy.allows_plan(int(plan.id)):
        return PLAN_UNAVAILABLE
    if not plan_has_pg_link(plan):
        return PLAN_UNAVAILABLE
    if other_category and not policy.other_category:
        return OWN_CATEGORY_ONLY
    if other_category and plan_uses_panel_groups(plan):
        return OTHER_CATEGORY_UNSUPPORTED
    try:
        renewal_terms(plan)
    except ValueError:
        return PLAN_UNAVAILABLE
    return None


async def _panel_for_shop(session: AsyncSession, shop_id: int | None):
    return await get_pg_for_reseller(session, shop_id) if shop_id else get_pg()


def _assert_reservable_quota(info: Any, now: datetime) -> None:
    """Refuse a service that already ran out (renew it instead) or that never runs out."""
    if not isinstance(info, dict):
        raise ValueError(PANEL_DOWN)
    status = str(info.get("status") or "").lower()
    if status == "disabled":
        raise ValueError(SERVICE_DISABLED)
    time_done, volume_done = exhausted_dimensions(info, now)
    if time_done or volume_done or status in {"expired", "limited"}:
        raise ValueError(SERVICE_ENDED)
    unlimited_time = not (info.get("expire") or info.get("expire_date") or info.get("on_hold_expire_duration"))
    if unlimited_time and not int(info.get("data_limit") or 0):
        raise ValueError(NEVER_ENDS)


async def _target_group_ids(pg: Any, plan: Plan) -> list[int]:
    """The panel groups a plan from another category moves the user onto."""
    try:
        ids = await plan_target_group_ids(pg, plan)
    except PANEL_ERRORS as exc:
        raise ValueError(PANEL_DOWN) from exc
    if not ids:
        raise ValueError(OTHER_CATEGORY_UNSUPPORTED)
    return ids


def reservation_terms(plan: Plan, *, other_category: bool, group_ids: list[int]) -> dict:
    """The renewal terms frozen on the reservation; another category carries nothing and moves groups."""
    terms = renewal_terms(plan)
    return other_category_terms(terms, group_ids) if other_category else terms


async def _assert_service_free(session: AsyncSession, service: UserService) -> None:
    if service.panel_missing_at is not None:
        raise ValueError(SERVICE_REMOVED_FROM_PANEL)
    if await is_frozen(session, service.id) or await is_service_held(session, service.id):
        raise ValueError(FROZEN_OR_HELD)


@dataclass(slots=True)
class _Prepared:
    service: UserService
    plan: Plan
    shop_id: int | None
    terms: dict
    other_category: bool


async def _prepare(
    session: AsyncSession, user: BotUser, service_id: int, plan_id: int, policy: ReservationPolicy
) -> _Prepared:
    """Every check that needs no lock, then the panel reads, outside any open transaction."""
    service = await owned_automation_service(session, user, service_id)
    shop_id = await service_shop_id(session, service)
    plan = await session.get(Plan, int(plan_id))
    if plan is None or plan.owner_reseller_id != shop_id:
        raise ValueError(PLAN_UNAVAILABLE)
    other = _is_other_category(await current_plan_of(session, service), plan)
    refusal = _plan_refusal(plan, policy, other_category=other)
    if refusal:
        raise ValueError(refusal)
    await _assert_service_free(session, service)
    await session.commit()
    pg = for_service(await _panel_for_shop(session, shop_id), service)
    try:
        info = await pg.get_user_by_id(int(service.pg_user_id))
    except PANEL_ERRORS as exc:
        raise ValueError(PANEL_DOWN) from exc
    _assert_reservable_quota(info, datetime.now(timezone.utc))
    group_ids = await _target_group_ids(pg, plan) if other else []
    return _Prepared(service, plan, shop_id, reservation_terms(plan, other_category=other, group_ids=group_ids), other)


async def create_reservation(
    session: AsyncSession, user: BotUser, service_id: int, plan_id: int, *, ui: dict, expected_price: int | None,
    code: str | None = None,
) -> ServiceReservation:
    """Pay for ``plan_id`` from the shop wallet now and hold it for ``service_id``.

    ``expected_price`` is the amount the confirm step showed, after ``code``.
    """
    policy = reservation_policy(ui)
    if not policy.enabled:
        raise ValueError(NOT_OFFERED)
    if code and not codes_offered(ui):
        raise ValueError(CODES_OFF)
    prepared = await _prepare(session, user, service_id, plan_id, policy)
    service_id = int(prepared.service.id)
    row = await get_automation(session, prepared.service)
    await session.commit()
    token = await claim_automation(session, service_id)
    if not token:
        raise ValueError(BUSY)
    try:
        return await _pay_locked(session, user, prepared, row, expected_price=expected_price, code=code)
    finally:
        await release_automation(session, service_id, token)


async def _hold_for_payment(
    session: AsyncSession, user: BotUser, prepared: _Prepared, *, price: int, code: str
) -> HeldCode:
    """Take the code; a refusal counts as a failed attempt, so paying is no way around that limit."""
    clean = clean_code(code)
    assert_code_attempts_left(int(user.id))
    try:
        return await hold_code(
            session, user_id=int(user.id), shop_id=prepared.shop_id, service_id=int(prepared.service.id),
            plan=prepared.plan, price=price, code=clean,
        )
    except ValueError as exc:
        record_code_failure(int(user.id))
        raise CodeError(str(exc)) from exc


async def _pay_locked(
    session: AsyncSession, user: BotUser, prepared: _Prepared, row, *, expected_price: int | None, code: str | None
) -> ServiceReservation:
    service, plan = prepared.service, prepared.plan
    try:
        await session.refresh(row)
        await session.refresh(user)
        await session.refresh(service)
        await session.refresh(plan)
        # A purchase the shop has paused does not block: the customer may reserve meanwhile.
        if Switches.of(row, await shop_offered_actions(session, prepared.shop_id)).any():
            raise ValueError(AUTOMATION_ON)
        if row.needs_review or row.pending_order_id:
            raise ValueError(REVIEW_PENDING)
        if user.is_blocked or service.bot_user_id != user.id or service.is_cancelled or service.cancellation_pending:
            raise ValueError(NOT_OFFERED)
        if await has_open_reservation(session, service.id):
            raise ValueError(ALREADY_RESERVED)
        price = int((await quote_product(session, plan, shop_id=prepared.shop_id)).price)
        held = await _hold_for_payment(session, user, prepared, price=price, code=code) if code else None
        amount = max(0, price - held.amount) if held else price
        assert_expected_price(PriceQuote(amount), expected_price)
        reservation = ServiceReservation(
            service_id=int(service.id), user_id=int(user.id), shop_id=prepared.shop_id, plan_id=int(plan.id),
            plan_name=str(plan.name)[:128], amount=amount, terms=json.dumps(prepared.terms),
            other_category=prepared.other_category, status=STATUS_RESERVED,
            discount_code=held.code if held else None, discount_amount=held.amount if held else 0,
        )
        session.add(reservation)
        await session.flush()
        if amount > 0:
            await debit_wallet(
                session, user, amount, f"رزرو پلن {plan.name} برای سرویس {service.pg_username} (#{reservation.id})",
                shop_id=prepared.shop_id, commit=False,
            )
        add_notice(
            session, shop_id=prepared.shop_id, bot_user_id=int(user.id), telegram_id=int(user.telegram_id),
            action=NOTICE_RESERVED, service_name=str(service.pg_username or ""), reason=str(plan.name),
            service_id=int(service.id),
        )
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise ValueError(ALREADY_RESERVED) from None
    except Exception:
        await session.rollback()
        raise
    await session.refresh(reservation)
    return reservation


async def refund_reservation(session: AsyncSession, reservation: ServiceReservation, *, reason: str) -> bool:
    """Close a ``reserved`` row and give its money back to the payer's wallet; False when it was not open.

    The claim and the credit share one commit: a second call, or an activation that claimed the row
    first, changes nothing.
    """
    now = datetime.now(timezone.utc)
    claim = await session.execute(
        update(ServiceReservation)
        .where(ServiceReservation.id == int(reservation.id), ServiceReservation.status == STATUS_RESERVED)
        .values(status=STATUS_CANCELLED, closed_reason=reason, closed_at=now)
        .execution_options(synchronize_session=False)
    )
    if claim.rowcount != 1:
        await session.rollback()
        return False
    await release_held_code(session, reservation)
    payer = await session.get(BotUser, int(reservation.user_id))
    amount = int(reservation.amount)
    if amount > 0:
        await credit_wallet(
            session, payer, amount, f"برگشت رزرو پلن {reservation.plan_name} (#{reservation.id})",
            shop_id=reservation.shop_id, commit=False,
        )
    if reason != CLOSED_BY_CUSTOMER and payer.telegram_id:
        service = await session.get(UserService, int(reservation.service_id)) if reservation.service_id else None
        add_notice(
            session, shop_id=reservation.shop_id, bot_user_id=int(payer.id), telegram_id=int(payer.telegram_id),
            action=NOTICE_REFUNDED, service_name=str(service.pg_username if service else ""),
            reason=CLOSED_LABELS.get(reason, ""), service_id=None,
        )
    await session.commit()
    await session.refresh(reservation)
    return True


async def cancel_reservation(session: AsyncSession, user: BotUser, service_id: int) -> ServiceReservation:
    """The customer's own cancel: only their open reservation, in the shop being used, before it activates."""
    service = await owned_automation_service(session, user, service_id)
    reservation = await open_reservation(session, service.id)
    if reservation is None or int(reservation.user_id) != int(user.id):
        raise ValueError(NOT_FOUND)
    if reservation.status != STATUS_RESERVED:
        raise ValueError(CANNOT_CANCEL)
    if not await refund_reservation(session, reservation, reason=CLOSED_BY_CUSTOMER):
        raise ValueError(CANNOT_CANCEL)
    return reservation


def _shop_clause(shop_id: int | None):
    return ServiceReservation.shop_id.is_(None) if shop_id is None else ServiceReservation.shop_id == int(shop_id)


async def list_reservations(
    session: AsyncSession, shop_id: int | None, *, before: int | None = None, limit: int = STAFF_LIST_LIMIT
) -> list[ServiceReservation]:
    """One desk's reservations, newest first (``shop_id`` None: the platform's own)."""
    query = select(ServiceReservation).where(_shop_clause(shop_id))
    if before is not None:
        query = query.where(ServiceReservation.id < int(before))
    return list(await session.scalars(query.order_by(ServiceReservation.id.desc()).limit(limit)))


async def staff_cancel_reservation(
    session: AsyncSession, reservation_id: int, *, shop_id: int | None
) -> ServiceReservation:
    """Refund an open reservation of the staff member's own desk."""
    reservation = await session.get(ServiceReservation, int(reservation_id))
    if reservation is None or reservation.shop_id != shop_id:
        raise ValueError("رزرو یافت نشد")
    if reservation.status != STATUS_RESERVED or not await refund_reservation(
        session, reservation, reason=CLOSED_BY_STAFF
    ):
        raise ValueError(CANNOT_CANCEL)
    return reservation
