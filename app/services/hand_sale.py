"""Sell by hand in one step: write the deposit down, then create or renew the account it paid for.

The customer needs no bot account: the sold panel account is kept on the deposit record. The record is claimed and
its target saved before the panel is called. When the answer is lost, ``check_sale`` looks the target up: a new
account by the name saved for it and the note only this record writes, a renewal by the end date it aimed at.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, DepositRecord, Plan
from app.services import deposit_delivery as delivery
from app.services import panel_accounts as accounts
from app.services.bot_user_admin import assert_plan_assignable
from app.services.db_safe import rollback_quiet
from app.services.deposit_delivery import CHECK, DELIVERED, DeliveryRequest, DeliveryTarget
from app.services.deposit_ledger import DepositError, DepositReuse, ManualDeposit, get_record, register_deposit
from app.services.deposit_matching import in_shop
from app.services.orders import generate_pg_username
from app.services.pasarguard import PasarGuardError
from app.services.payg_charges import settle_confirmed_charge
from app.services.plan_user_create import PlanUserOrder, PlanUserRefused
from app.services.plans_catalog import list_catalog_plans
from app.services.redact import user_safe_error
from app.services.staff_audit import StaffActor, add_staff_action
from app.services.volume_allocation import is_hard_panel_rejection

logger = logging.getLogger(__name__)

NEW, RENEW = "new", "renew"
# The panel keeps whole seconds and a customer's own renewal starts a moment after the claim.
RENEWAL_TOLERANCE = timedelta(minutes=2)
PLANS_SHOWN = 100

PICK_PLAN = "پلن را انتخاب کنید"
UNKNOWN_OUTCOME = "پنل جواب نداد و معلوم نیست اکانت ساخته یا تمدید شده باشد. «بررسی در پنل» را بزنید."
CANNOT_CHECK = "نتیجهٔ این تحویل خودکار معلوم نمی‌شود. اکانت مشتری را در پنل ببینید و بعد اجازهٔ تلاش دوباره بدهید."
NOT_WAITING = "این تحویل منتظر بررسی نیست"


@dataclass(frozen=True, slots=True)
class AccountSale:
    """What to give: a new account of the plan, or a fresh period of it for ``account_id``."""

    plan_id: int
    account_id: int | None = None

    @property
    def purpose(self) -> str:
        return NEW if self.account_id is None else RENEW


@dataclass(frozen=True, slots=True)
class PreparedSale:
    """A sale whose plan and account were checked against the shop and the person's rights."""

    staff: dict
    shop_id: int | None
    plan: Plan
    account: accounts.PanelAccount | None


@dataclass(frozen=True, slots=True)
class SaleResult:
    record_id: int
    # False when this was a repeat of a sale that had already started.
    is_new: bool


class SaleNotDelivered(DepositError):
    """The deposit is written down but the account was not given; ``record_id`` is where to go on."""

    def __init__(self, message: str, record_id: int) -> None:
        super().__init__(message)
        self.record_id = record_id


def may_sell(staff: dict, purpose: str) -> bool:
    can_create, can_renew = delivery.allowed_deliveries(staff)
    return can_create if purpose == NEW else can_renew


async def sale_plans(session: AsyncSession, staff: dict) -> list[Plan]:
    """The plans staff may sell by hand."""
    plans = await list_catalog_plans(session, staff, include_trial=False)
    return [plan for plan in plans if plan.is_active][:PLANS_SHOWN]


async def prepare_sale(session: AsyncSession, staff: dict, shop_id: int | None, sale: AccountSale) -> PreparedSale:
    """Check the plan, the person's rights and the account before anything is written."""
    if not may_sell(staff, sale.purpose):
        raise DepositError(delivery.DENIED)
    plan = await delivery.requested_plan(session, staff, sale.plan_id)
    if plan is None:
        raise DepositError(PICK_PLAN)
    if sale.account_id is None:
        assert_plan_assignable(plan, shop_id=shop_id, staff=staff)
        return PreparedSale(staff, shop_id, plan, None)
    return PreparedSale(staff, shop_id, plan, await accounts.account_by_id(session, shop_id, sale.account_id))


async def sell(
    session: AsyncSession, staff: dict, shop_id: int | None, deposit: ManualDeposit, sale: AccountSale, *,
    actor: StaffActor, request_key: str, reuse: DepositReuse | None = None,
) -> SaleResult:
    """Write the deposit down and deliver what it paid for. Safe to repeat. Commits.

    A deposit used before is refused before anything is sold. ``SaleNotDelivered`` leaves the deposit written down.
    """
    prepared = await prepare_sale(session, staff, shop_id, sale)
    record = await register_deposit(
        session, shop_id, replace(deposit, purpose=sale.purpose), actor=actor, request_key=request_key,
        reuse=reuse,
    )
    record_id, was_started = int(record.id), record.delivery_status is not None
    await session.commit()
    if was_started:
        return SaleResult(record_id, is_new=False)
    try:
        await _deliver(session, prepared, record_id, actor)
    except ValueError as exc:
        raise SaleNotDelivered(str(exc), record_id) from exc
    return SaleResult(record_id, is_new=True)


async def deliver_sale(
    session: AsyncSession, staff: dict, shop_id: int | None, record_id: int, sale: AccountSale, *, actor: StaffActor
) -> None:
    """The same for a deposit that is already written down. Commits."""
    record = await get_record(session, shop_id, record_id)
    if not delivery.is_deliverable(record):
        raise DepositError(delivery.ALREADY_STARTED)
    await _deliver(session, await prepare_sale(session, staff, shop_id, sale), record_id, actor)


async def _deliver(session: AsyncSession, sale: PreparedSale, record_id: int, actor: StaffActor) -> None:
    service = sale.account.service if sale.account else None
    if service is not None:
        # A bot customer's service keeps its own row, limits and notice up to date.
        request = DeliveryRequest(int(service.bot_user_id), plan_id=int(sale.plan.id), service_id=int(service.id))
        await delivery.deliver(session, sale.staff, sale.shop_id, record_id, request, actor=actor)
        return
    record = await get_record(session, sale.shop_id, record_id)
    amount = int(record.amount)
    target = await _target(session, sale, record)
    await delivery.claim_delivery(session, sale.shop_id, record_id, target)
    try:
        user_id = await _write_to_panel(session, sale, record_id, target, actor)
    except Exception as exc:
        await _settle_failure(session, record_id, exc)
        raise DepositError(_failure_text(exc)) from exc
    await delivery.finish_delivery(session, record_id, DELIVERED, purpose=_purpose(sale), panel_user_id=user_id)
    _log_delivery(session, actor, record_id, amount)
    await session.commit()


def _purpose(sale: PreparedSale) -> str:
    return RENEW if sale.account else NEW


def _log_delivery(session: AsyncSession, actor: StaffActor, record_id: int, amount: int) -> None:
    add_staff_action(
        session, actor, action="deposit_deliver", target_type="deposit", target_id=record_id, amount=amount
    )


async def _target(session: AsyncSession, sale: PreparedSale, record: DepositRecord) -> DeliveryTarget:
    if sale.account is not None:
        account = sale.account
        return DeliveryTarget(sale.plan.name, account.username, account.user_id, delivery.renewal_end(sale.plan))
    # A try after a lost answer uses the same name, which the panel accepts only once.
    name = await _name_of_earlier_try(session, sale.shop_id, record) or await _new_name(session, sale, int(record.id))
    return DeliveryTarget(sale.plan.name, name)


async def _new_name(session: AsyncSession, sale: PreparedSale, record_id: int) -> str:
    # The shop's naming pattern may ask for a buyer; the sale's number stands in for one.
    buyer = BotUser(username=f"sale{record_id}", telegram_id=record_id)
    return await generate_pg_username(session, user_id=record_id, user=buyer, plan=sale.plan, reseller_id=sale.shop_id)


async def _name_of_earlier_try(session: AsyncSession, shop_id: int | None, record: DepositRecord) -> str | None:
    name = record.panel_username
    if not name or record.panel_user_id is not None:
        return None
    found = await accounts.read_account(session, shop_id, username=name)
    if found is None:
        return name
    if not _is_made_for(found, int(record.id)):
        return None
    # The lost request arrived after all: one tap on «بررسی در پنل» closes the sale with that account.
    await session.execute(
        update(DepositRecord)
        .where(DepositRecord.id == int(record.id), DepositRecord.delivery_status.is_(None))
        .values(delivery_status=CHECK)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    raise DepositError(UNKNOWN_OUTCOME)


async def _write_to_panel(
    session: AsyncSession, sale: PreparedSale, record_id: int, target: DeliveryTarget, actor: StaffActor
) -> int | None:
    if sale.account is not None:
        charge_key = await delivery.renewal_charge_key(session, sale.shop_id, record_id, sale.plan.id)
        await accounts.renew_account(session, accounts.Renewal(
            sale.account, sale.plan, sale.shop_id, sale.staff, target.renews_until, charge_key
        ))
        return sale.account.user_id
    return await accounts.create_account(session, PlanUserOrder(
        plan=sale.plan, shop_id=sale.shop_id, staff=sale.staff, username=str(target.panel_username),
        note=f"{sale_note(record_id)} by {actor.label[:64]}",
        charge_key=delivery.charge_key(record_id, sale.plan.id),
    ))


def sale_note(record_id: int) -> str:
    """The start of the panel note that marks an account as the one this record paid for."""
    return f"PGClockBot hand sale #{int(record_id)}"


def _is_made_for(account: dict[str, Any], record_id: int) -> bool:
    note = str(account.get("note") or "")
    return note == sale_note(record_id) or note.startswith(f"{sale_note(record_id)} ")


def _is_surely_undone(exc: Exception) -> bool:
    return isinstance(exc, PlanUserRefused) or is_hard_panel_rejection(exc)


def _failure_text(exc: Exception) -> str:
    if isinstance(exc, PlanUserRefused):
        return str(exc)
    if _is_surely_undone(exc) and isinstance(exc, PasarGuardError):
        return exc.user_message(fallback="پنل این درخواست را نپذیرفت")
    return UNKNOWN_OUTCOME


async def _settle_failure(session: AsyncSession, record_id: int, exc: Exception) -> None:
    """Open the record again when nothing was given; otherwise leave it to be checked."""
    logger.warning("hand sale failed record=%s (%s)", record_id, type(exc).__name__, exc_info=True)
    await rollback_quiet(session)
    status = None if _is_surely_undone(exc) else CHECK
    note = _failure_text(exc) if status is None else user_safe_error(exc, limit=200)
    await delivery.finish_delivery(session, record_id, status, delivery_note=note[:255])
    await session.commit()


async def check_sale(
    session: AsyncSession, staff: dict, shop_id: int | None, record_id: int, *, actor: StaffActor
) -> bool:
    """Look an unknown outcome up in the panel: True closes it as delivered, False opens it for another try. Commits.

    A delivered sale also closes the PAYG charge its lost answer left open. An account that is not there keeps the
    charge: the request may still arrive, and the next try reuses it.
    ``DepositError`` when the panel does not answer or its answer proves nothing.
    """
    if not delivery.may_deliver(staff):
        raise DepositError(delivery.DENIED)
    record = await get_record(session, shop_id, record_id)
    waiting = await session.scalar(
        select(DepositRecord.id).where(DepositRecord.id == int(record_id), in_shop(shop_id), delivery.needs_check())
    )
    if waiting is None:
        raise DepositError(NOT_WAITING)
    if not can_check(record):
        raise DepositError(CANNOT_CHECK)
    amount = int(record.amount)
    account_id = await _delivered_account(session, shop_id, record)
    values: dict[str, object] = {"delivery_status": None, "delivery_note": None}
    if account_id is not None:
        service_id = await accounts.service_on_account(session, shop_id, account_id)
        values |= {"delivery_status": DELIVERED, "panel_user_id": account_id, "service_id": service_id}
    closed = await session.execute(
        update(DepositRecord)
        .where(DepositRecord.id == int(record_id), in_shop(shop_id), delivery.needs_check())
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if closed.rowcount != 1:
        raise DepositError(NOT_WAITING)
    if account_id is not None:
        if shop_id is not None:
            await settle_confirmed_charge(session, shop_id=shop_id, key_prefix=delivery.charge_key_prefix(record_id))
        _log_delivery(session, actor, int(record_id), amount)
    await session.commit()
    return account_id is not None


def can_check(record: DepositRecord) -> bool:
    """Whether the panel can prove this delivery: a saved name, or the end date a renewal aimed at."""
    return bool(record.panel_username) and (record.panel_user_id is None or record.renews_until is not None)


async def _delivered_account(session: AsyncSession, shop_id: int | None, record: DepositRecord) -> int | None:
    """The account's id when the panel shows the delivery happened."""
    renews_until, wanted_id, name = record.renews_until, record.panel_user_id, record.panel_username
    if wanted_id is None:
        found = await accounts.read_account(session, shop_id, username=name)
        return int(found["id"]) if found and found.get("id") and _is_made_for(found, int(record.id)) else None
    found = await accounts.read_account(session, shop_id, user_id=int(wanted_id))
    end = accounts.expires_at(found) if found else None
    is_renewed = end is not None and renews_until is not None and abs(end - renews_until) <= RENEWAL_TOLERANCE
    return int(wanted_id) if is_renewed else None


async def sale_link(session: AsyncSession, staff: dict, shop_id: int | None, record: DepositRecord) -> str | None:
    """The live subscription link of a delivered sale; None when there is none to show this person."""
    if record.delivery_status != DELIVERED or not record.panel_user_id or not delivery.may_deliver(staff):
        return None
    return accounts.account_link(await accounts.read_account(session, shop_id, user_id=int(record.panel_user_id)))
