"""Apply a paid reservation once its service runs out; refund one whose service is gone.

Each open reservation is visited by the job. One whose service was cancelled, deleted, moved to
another customer or whose plan row was deleted is refunded to the payer (``refund_reservation``).
Otherwise, under the service's automation lock, the panel is read: when time or volume has run out
(or, for a plan that carries everything, within the shop's ahead window) the reservation is moved
into a paid renewal order in one commit (claim ``reserved`` -> ``activating``, order, payment), and
the order is delivered by the normal renewal path with the frozen terms. A delivery that fails is
listed for the delivery-recovery job, which retries it and refunds it if it never applies; the
reservation follows its order to ``done`` or ``failed``. No money moves twice: the reservation's
money moves into the order by the same claim that makes the order paid.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    BotUser,
    Order,
    OrderStatus,
    Payment,
    PaymentMethod,
    PaymentStatus,
    Plan,
    ServiceReservation,
    UserService,
)
from app.services.account_hold_guard import is_service_held
from app.services.auto_renew_timing import is_active
from app.services.bot_user_admin import sync_service_quota_cache
from app.services.customer_notice_queue import add_notice
from app.services.formatting import parse_expire
from app.services.orders import _claim_payable_order, apply_renewal
from app.services.panel_identity import for_service
from app.services.pasarguard import failure_text
from app.services.service_automation import (
    _queue_failed_order,
    claim_automation,
    exhausted_dimensions,
    get_automation,
    release_automation,
)
from app.services.service_cancellations import lock_service_mutation
from app.services.service_freeze_guard import is_frozen
from app.services.service_reservation_discounts import hand_code_to_order
from app.services.service_renewals import assert_service_quota_available, terms_carry
from app.services.service_reservation_settings import (
    CLOSED_OWNER_CHANGED,
    CLOSED_PLAN_GONE,
    CLOSED_SERVICE_GONE,
    NOTICE_DONE,
    NOTICE_REMINDER,
    OPEN_STATUSES,
    STATUS_ACTIVATING,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_RESERVED,
    ReservationPolicy,
    reservation_policy,
)
from app.services.service_reservations import PANEL_ERRORS, _panel_for_shop, refund_reservation
from app.services.service_scope import service_shop_id
from app.services.switched_off import is_switched_off
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)

BATCH = 100
# Order states after which the reservation is settled with its order.
CLOSED_ORDER_STATES = (OrderStatus.CANCELLED.value, OrderStatus.REJECTED.value)
REMINDER_CODE_PREFIX = "pre:"


async def open_reservation_ids(session: AsyncSession, *, after_id: int, limit: int = BATCH) -> list[tuple[int, int | None]]:
    """``(id, shop_id)`` of open reservations after ``after_id`` (keyset), for the job."""
    rows = await session.execute(
        select(ServiceReservation.id, ServiceReservation.shop_id)
        .where(ServiceReservation.id > int(after_id), ServiceReservation.status.in_(OPEN_STATUSES))
        .order_by(ServiceReservation.id)
        .limit(limit)
    )
    return [(int(rid), int(shop) if shop else None) for rid, shop in rows.all()]


async def process_reservation(session: AsyncSession, reservation_id: int, bot) -> None:
    """One job pass over one reservation; every change is claimed, so a repeated pass is harmless."""
    row = await session.get(ServiceReservation, int(reservation_id), populate_existing=True)
    if row is None or row.status not in OPEN_STATUSES:
        return
    if row.status == STATUS_ACTIVATING:
        await settle_activation(session, row)
        return
    service = await session.get(UserService, int(row.service_id)) if row.service_id else None
    reason = await _close_reason(session, row, service)
    if reason is not None:
        await refund_reservation(session, row, reason=reason)
        return
    payer = await session.get(BotUser, int(row.user_id))
    if payer is None or payer.is_blocked or await is_frozen(session, service.id) or await is_service_held(session, service.id):
        return
    plan = await session.get(Plan, int(row.plan_id)) if row.plan_id else None
    if plan is None:
        await refund_reservation(session, row, reason=CLOSED_PLAN_GONE)
        return
    service_id = int(service.id)
    await get_automation(session, service)
    await session.commit()
    token = await claim_automation(session, service_id)
    if not token:
        return
    try:
        await _activate_if_due(session, row, service, plan, payer, bot)
    finally:
        await session.rollback()
        await release_automation(session, service_id, token)


async def _close_reason(session: AsyncSession, row: ServiceReservation, service: UserService | None) -> str | None:
    """Why the reservation can never be applied, or None while it still can."""
    if service is None or service.is_cancelled or not service.pg_user_id:
        return CLOSED_SERVICE_GONE
    if (service.remark or "").strip() == "linked" or service.panel_missing_at is not None:
        return CLOSED_SERVICE_GONE
    if int(service.bot_user_id) != int(row.user_id) or await service_shop_id(session, service) != row.shop_id:
        return CLOSED_OWNER_CHANGED
    return None


async def _has_outstanding_order(session: AsyncSession, service_id: int) -> bool:
    found = await session.scalar(
        select(Order.id)
        .where(
            Order.service_id == int(service_id),
            Order.status.in_([OrderStatus.PAID.value, OrderStatus.DELIVERING.value]),
        )
        .limit(1)
    )
    return found is not None


def is_due(info: dict, terms: dict, policy: ReservationPolicy, now: datetime) -> bool:
    """Run out now, or within the ahead window for terms that carry both time and volume."""
    time_done, volume_done = exhausted_dimensions(info, now)
    if time_done or volume_done:
        return True
    if policy.ahead_hours <= 0 or not is_active(info) or not all(terms_carry(terms)):
        return False
    expire = parse_expire(info.get("expire") or info.get("expire_date"))
    return expire is not None and expire > now and (expire - now).total_seconds() <= policy.ahead_hours * 3600


async def _activate_if_due(
    session: AsyncSession, row: ServiceReservation, service: UserService, plan: Plan, payer: BotUser, bot
) -> None:
    if service.cancellation_pending or await _has_outstanding_order(session, service.id):
        return
    ui = await get_all_settings(session, reseller_id=int(row.shop_id) if row.shop_id else 0)
    policy = reservation_policy(ui)
    terms = json.loads(row.terms)
    await session.commit()
    pg = for_service(await _panel_for_shop(session, row.shop_id), service)
    try:
        info = await pg.get_user_by_id(int(service.pg_user_id))
    except PANEL_ERRORS:
        logger.warning("reservation panel read failed reservation=%s", row.id, exc_info=True)
        return
    if not isinstance(info, dict):
        return
    sync_service_quota_cache(service, info)
    await session.commit()
    now = datetime.now(timezone.utc)
    if is_switched_off(info):
        # Off by staff: the paid period starts when they turn the service on again.
        return
    if not is_due(info, terms, policy, now):
        await _remind(session, row, service, payer, info, policy, now)
        return
    order = await _move_to_order(session, row, service, plan)
    if order is not None:
        await _deliver(session, row, order, service, plan, payer, bot)


async def _remind(
    session: AsyncSession, row: ServiceReservation, service: UserService, payer: BotUser,
    info: dict, policy: ReservationPolicy, now: datetime,
) -> None:
    """One notice per period when the time left falls inside the shop's reminder window."""
    expire = parse_expire(info.get("expire") or info.get("expire_date"))
    if policy.reminder_hours <= 0 or expire is None or expire <= now:
        return
    if (expire - now).total_seconds() > policy.reminder_hours * 3600:
        return
    code = f"{REMINDER_CODE_PREFIX}{int(expire.timestamp())}"
    claim = await session.execute(
        update(ServiceReservation)
        .where(
            ServiceReservation.id == int(row.id), ServiceReservation.status == STATUS_RESERVED,
            (ServiceReservation.notice.is_(None)) | (ServiceReservation.notice != code),
        )
        .values(notice=code)
        .execution_options(synchronize_session=False)
    )
    if claim.rowcount != 1:
        await session.rollback()
        return
    add_notice(
        session, shop_id=row.shop_id, bot_user_id=int(payer.id), telegram_id=int(payer.telegram_id),
        action=NOTICE_REMINDER, service_name=str(service.pg_username or ""), reason=row.plan_name,
        service_id=int(service.id),
    )
    await session.commit()


async def _move_to_order(
    session: AsyncSession, row: ServiceReservation, service: UserService, plan: Plan
) -> Order | None:
    """Claim the reservation and turn its money into a paid renewal order, all in one commit."""
    try:
        await lock_service_mutation(session, service.id)
        await assert_service_quota_available(session, service.id)
    except ValueError:
        await session.rollback()
        return None
    claim = await session.execute(
        update(ServiceReservation)
        .where(ServiceReservation.id == int(row.id), ServiceReservation.status == STATUS_RESERVED)
        .values(status=STATUS_ACTIVATING, activated_at=datetime.now(timezone.utc))
        .execution_options(synchronize_session=False)
    )
    if claim.rowcount != 1:
        await session.rollback()
        return None
    order = Order(
        user_id=int(row.user_id), plan_id=int(plan.id), amount=int(row.amount), status=OrderStatus.PENDING.value,
        # ``:auto``: this module reports the result to the customer, and it is not a manual renewal.
        note=f"renew:{int(service.id)}:auto", service_id=int(service.id), reseller_id=row.shop_id,
        renewal_snapshot=row.terms, discount_code=row.discount_code, discount_amount=int(row.discount_amount or 0),
    )
    session.add(order)
    await session.flush()
    await hand_code_to_order(session, row, order)
    await _claim_payable_order(session, order, payment_method=PaymentMethod.WALLET.value)
    session.add(Payment(
        order_id=order.id, user_id=int(row.user_id), amount=int(row.amount), method=PaymentMethod.WALLET.value,
        status=PaymentStatus.APPROVED.value, wallet_shop_id=row.shop_id,
    ))
    await session.execute(
        update(ServiceReservation).where(ServiceReservation.id == int(row.id)).values(order_id=int(order.id))
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    await session.refresh(row)
    return order


async def _deliver(
    session: AsyncSession, row: ServiceReservation, order: Order, service: UserService, plan: Plan,
    payer: BotUser, bot,
) -> None:
    try:
        order = await apply_renewal(session, order, service, plan)
    except Exception as exc:  # noqa: BLE001 - the paid order is handed to delivery recovery below
        logger.exception("reservation delivery needs recovery reservation=%s order=%s", row.id, order.id)
        await session.rollback()
        await session.refresh(order)
        if order.status != OrderStatus.DELIVERED.value:
            await _queue_failed_order(session, order, payer, bot, error=failure_text(exc))
            return
    await settle_activation(session, row)


async def settle_activation(session: AsyncSession, row: ServiceReservation) -> None:
    """Follow the reservation's order: ``done`` (and tell the customer) once delivered, ``failed`` once closed."""
    order = await session.get(Order, int(row.order_id), populate_existing=True) if row.order_id else None
    if order is not None and order.status == OrderStatus.DELIVERED.value:
        target = STATUS_DONE
    elif order is None or order.status in CLOSED_ORDER_STATES:
        # Recovery refunded it (and told the customer) or staff closed it.
        target = STATUS_FAILED
    else:
        return
    claim = await session.execute(
        update(ServiceReservation)
        .where(ServiceReservation.id == int(row.id), ServiceReservation.status == STATUS_ACTIVATING)
        .values(status=target, closed_at=datetime.now(timezone.utc))
        .execution_options(synchronize_session=False)
    )
    if claim.rowcount != 1:
        await session.rollback()
        return
    payer = await session.get(BotUser, int(row.user_id))
    if target == STATUS_DONE and payer is not None and payer.telegram_id:
        service = await session.get(UserService, int(row.service_id)) if row.service_id else None
        add_notice(
            session, shop_id=row.shop_id, bot_user_id=int(payer.id), telegram_id=int(payer.telegram_id),
            action=NOTICE_DONE, service_name=str(service.pg_username if service else ""), reason=row.plan_name,
            service_id=int(row.service_id) if row.service_id else None,
        )
    await session.commit()
