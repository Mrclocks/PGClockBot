"""Deliver a sale support staff made by hand from its deposit record: a new service or a renewal, once.

The record is claimed and committed before the panel is called. A delivery that fails after the claim may still
have created or changed the service, so the record goes to ``check``: a person looks at the panel and only then
allows another try.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import ColumnElement, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, DepositRecord, Plan, ShopStaffAction, UserService
from app.services.bot_user_admin import (
    admin_provision_service,
    admin_renew_service,
    customer_service_actions,
    get_owned_service,
    load_user_services,
)
from app.services.customer_action_notices import NoticeTarget, notify_customers
from app.services.db_safe import rollback_quiet
from app.services.deposit_ledger import DepositError, get_record
from app.services.deposit_matching import DELIVERING, SOURCE_MANUAL, STATUS_USED, in_shop
from app.services.plans_catalog import get_owned_plan, list_catalog_plans
from app.services.redact import user_safe_error
from app.services.staff_audit import StaffActor, add_staff_action
from app.services.user_search import customer_extra_clause, search_bot_users
from app.services.users_ops import scoped_users_where

logger = logging.getLogger(__name__)

DELIVERED, CHECK = "delivered", "check"
DELIVERY_LABELS = {DELIVERING: "در حال تحویل", DELIVERED: "تحویل شد", CHECK: "نیاز به بررسی"}
RETRY_ALLOWED = "deposit_delivery_reset"
CUSTOMER_CHOICES = 8
SERVICE_CHOICES = 30
RENEW_REASON = "پرداخت شما ثبت شد"

DENIED = "برای این تحویل، دسترسی ساخت یا ویرایش سرویس مشتری را ندارید"
CUSTOMER_GONE = "این مشتری در فروشگاه شما پیدا نشد"
PLAN_GONE = "پلن پیدا نشد یا غیرفعال است"
ALREADY_STARTED = "این واریز قبلاً تحویل شده، در حال تحویل است یا دیگر معتبر نیست"
UNKNOWN_OUTCOME = "تحویل کامل نشد. پیش از تلاش دوباره، سرویس مشتری را در پنل بررسی کنید."


@dataclass(frozen=True, slots=True)
class DeliveryRequest:
    """Whom to deliver to: a new service of ``plan_id``, or a renewal of ``service_id`` (with that plan or its own)."""

    customer_id: int
    plan_id: int | None = None
    service_id: int | None = None


@dataclass(frozen=True, slots=True)
class DeliveryTarget:
    """What a delivery aims at, so a lost answer can be looked up in the panel."""

    plan_name: str
    panel_username: str | None = None
    # Set for a renewal only: a new account has no id before the panel answers.
    panel_user_id: int | None = None
    renews_until: datetime | None = None


@dataclass(frozen=True, slots=True)
class DeliveryChoices:
    customer: BotUser
    plans: list[Plan]
    services: list[UserService]
    can_create: bool


def no_choice_text(choices: DeliveryChoices) -> str:
    """Why nothing can be delivered to this customer; "" while there is something to pick."""
    if choices.services or (choices.can_create and choices.plans):
        return ""
    if choices.can_create:
        return "پلن فعالی برای ساخت سرویس نیست؛ اول در «فروش و پلن‌ها» پلن بسازید."
    return "این مشتری سرویسی برای تمدید ندارد و نقش شما اجازهٔ ساخت سرویس تازه را نمی‌دهد."


def may_deliver(staff: dict) -> bool:
    return any(allowed_deliveries(staff))


def allowed_deliveries(staff: dict) -> tuple[bool, bool]:
    """Whether staff may create a new service, and renew an existing one, by the rules of the customer screens."""
    actions = customer_service_actions(staff)
    return bool(actions.get("create")), bool(actions.get("update"))


def is_deliverable(record: DepositRecord) -> bool:
    return record.source == SOURCE_MANUAL and record.status == STATUS_USED and record.delivery_status is None


async def find_customers(session: AsyncSession, shop_id: int | None, query: str) -> list[BotUser]:
    found, _more = await search_bot_users(
        session, query, scope=scoped_users_where(shop_id), limit=CUSTOMER_CHOICES,
        also=customer_extra_clause(query, shop_id=shop_id),
    )
    return found


async def _customer(session: AsyncSession, shop_id: int | None, customer_id: int) -> BotUser:
    customer = await session.scalar(
        select(BotUser).where(BotUser.id == int(customer_id), scoped_users_where(shop_id)).limit(1)
    )
    if customer is None:
        raise DepositError(CUSTOMER_GONE)
    return customer


async def delivery_choices(session: AsyncSession, staff: dict, shop_id: int | None, customer_id: int) -> DeliveryChoices:
    """The plans and services staff may pick for one customer of the shop."""
    if not may_deliver(staff):
        raise DepositError(DENIED)
    customer = await _customer(session, shop_id, customer_id)
    plans = [plan for plan in await list_catalog_plans(session, staff, include_trial=False) if plan.is_active]
    can_create, can_renew = allowed_deliveries(staff)
    services = await load_user_services(session, int(customer.id), shop_id=shop_id) if can_renew else []
    return DeliveryChoices(customer, plans, services[:SERVICE_CHOICES], can_create)


async def requested_plan(session: AsyncSession, staff: dict, plan_id: int | None) -> Plan | None:
    if plan_id is None:
        return None
    plan = await get_owned_plan(session, int(plan_id), staff)
    if plan is None or not plan.is_active or plan.is_trial:
        raise DepositError(PLAN_GONE)
    return plan


async def claim_delivery(session: AsyncSession, shop_id: int | None, record_id: int, target: DeliveryTarget) -> None:
    """Take the record for one delivery and save what it aims at, before the panel is called. Commits."""
    claimed = await session.execute(
        update(DepositRecord)
        .where(
            DepositRecord.id == int(record_id), in_shop(shop_id), DepositRecord.source == SOURCE_MANUAL,
            DepositRecord.status == STATUS_USED, DepositRecord.delivery_status.is_(None),
        )
        .values(
            delivery_status=DELIVERING, delivery_note=None, delivery_at=func.now(), panel_username=target.panel_username,
            panel_user_id=target.panel_user_id, renews_until=target.renews_until, plan_name=target.plan_name,
        )
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    if claimed.rowcount != 1:
        raise DepositError(ALREADY_STARTED)


async def finish_delivery(session: AsyncSession, record_id: int, status: str | None, **values: object) -> None:
    """Close the claim: delivered, to be checked, or (``None``) open again because nothing was delivered."""
    await session.execute(
        update(DepositRecord)
        .where(DepositRecord.id == int(record_id), DepositRecord.delivery_status == DELIVERING)
        .values(delivery_status=status, delivery_at=func.now(), **values)
        .execution_options(synchronize_session=False)
    )


def charge_key_prefix(record_id: int) -> str:
    """The start of the PAYG request key of every try to deliver this record."""
    return f"hand-sale:{int(record_id)}:"


def charge_key(record_id: int, plan_id: int) -> str:
    """The same record and plan are charged once, also when the delivery is tried again."""
    return f"{charge_key_prefix(record_id)}{int(plan_id)}"


async def renewal_charge_key(session: AsyncSession, shop_id: int | None, record_id: int, plan_id: int) -> str:
    """``charge_key`` for a renewal, new after every try a person allowed without proof from the panel.

    The earlier renewal may have been applied after all, so its charge is not reused and stays for the owner.
    """
    allowed_tries = await session.scalar(select(func.count()).select_from(ShopStaffAction).where(
        ShopStaffAction.shop_id.is_(None) if shop_id is None else ShopStaffAction.shop_id == int(shop_id),
        ShopStaffAction.action == RETRY_ALLOWED, ShopStaffAction.target_type == "deposit",
        ShopStaffAction.target_id == int(record_id),
    ))
    key = charge_key(record_id, plan_id)
    return f"{key}:retry{int(allowed_tries)}" if allowed_tries else key


def renewal_end(plan: Plan) -> datetime | None:
    """When a renewal made now ends; None for a plan without an end."""
    return datetime.now(timezone.utc) + timedelta(days=int(plan.duration_days)) if plan.duration_days else None


def _target(plan: Plan, service: UserService | None) -> DeliveryTarget:
    if service is None:
        return DeliveryTarget(plan.name)
    return DeliveryTarget(plan.name, service.pg_username, service.pg_user_id, renewal_end(plan))


async def deliver(
    session: AsyncSession, staff: dict, shop_id: int | None, record_id: int, request: DeliveryRequest, *, actor: StaffActor
) -> int:
    """Create or renew the customer's service for this deposit; returns the service id. Commits."""
    if not allowed_deliveries(staff)[0 if request.service_id is None else 1]:
        raise DepositError(DENIED)
    record = await get_record(session, shop_id, record_id)
    amount = int(record.amount)
    customer = await _customer(session, shop_id, request.customer_id)
    customer_id, telegram_id = int(customer.id), int(customer.telegram_id or 0)
    plan = await requested_plan(session, staff, request.plan_id)
    service = None
    if request.service_id is not None:
        service = await get_owned_service(
            session, bot_user_id=customer_id, service_id=int(request.service_id), shop_id=shop_id
        )
        plan = plan or service.plan
    if plan is None:
        raise DepositError("پلن را انتخاب کنید")
    await claim_delivery(session, shop_id, record_id, _target(plan, service))
    try:
        if service is None:
            created = await admin_provision_service(
                session, customer, plan, shop_id=shop_id, staff=staff, actor=actor.label
            )
            service_id, panel_user_id = int(created.id), created.pg_user_id
            panel_username = created.pg_username
        else:
            service_id, panel_user_id, panel_username = int(service.id), service.pg_user_id, service.pg_username
            key = await renewal_charge_key(session, shop_id, record_id, plan.id)
            await admin_renew_service(session, service, plan=plan, staff=staff, charge_key=key)
    except Exception as exc:
        logger.warning("deposit delivery failed record=%s", record_id, exc_info=True)
        await rollback_quiet(session)
        await finish_delivery(session, record_id, CHECK, delivery_note=user_safe_error(exc, limit=200))
        await session.commit()
        raise DepositError(UNKNOWN_OUTCOME) from exc
    await finish_delivery(
        session, record_id, DELIVERED, service_id=service_id, panel_user_id=panel_user_id, panel_username=panel_username
    )
    add_staff_action(
        session, actor, action="deposit_deliver", target_type="deposit", target_id=int(record_id), amount=amount
    )
    await session.commit()
    if service is not None:
        name = service.pg_username or ""
        await notify_customers(
            session, [NoticeTarget(customer_id, telegram_id, shop_id, name)], action="service_renew", reason=RENEW_REASON
        )
    return service_id


def needs_check() -> ColumnElement[bool]:
    """Deliveries whose outcome is unknown; a process that stopped in the middle leaves its claim behind."""
    return or_(
        DepositRecord.delivery_status == CHECK,
        (DepositRecord.delivery_status == DELIVERING)
        & (DepositRecord.delivery_at < func.now() - func.make_interval(0, 0, 0, 0, 0, 15)),
    )


async def allow_retry(
    session: AsyncSession, shop_id: int | None, record_id: int, *, reason: str, actor: StaffActor
) -> None:
    """A person checked the panel: nothing was delivered, so the record may be delivered again. Commits."""
    await get_record(session, shop_id, record_id)
    cleared = await session.execute(
        update(DepositRecord)
        .where(
            DepositRecord.id == int(record_id), in_shop(shop_id), needs_check(),
        )
        .values(delivery_status=None, delivery_note=None, delivery_at=None)
        .execution_options(synchronize_session=False)
    )
    if cleared.rowcount != 1:
        raise DepositError("این تحویل منتظر بررسی نیست")
    add_staff_action(
        session, actor, action=RETRY_ALLOWED, target_type="deposit", target_id=int(record_id), reason=reason
    )
    await session.commit()
