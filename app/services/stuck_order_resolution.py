"""Close a paid order that never got a service: refund it, record a manual delivery, or close it.

Such an order sits in «تحویل ناموفق» as «گیرکرده». Every action claims the order with one atomic
UPDATE (status paid/delivering, no service, not touched for a while), so pressing twice, or two
admins at once, changes it once; the refund and the status change are one transaction.

Renewal, add-on and reseller-application orders are closed here too. A refund is refused only
when the panel may already have applied the change (an attempt with an unknown outcome) or the
application it paid for was approved; those can still be closed without moving money.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    BotUser,
    DeliveryFailure,
    Order,
    OrderStatus,
    delivered_stamp,
    Payment,
    PaymentStatus,
    ResellerApplication,
    ResellerApplicationStatus,
)
from app.services.customer_notice_buttons import customer_notice_markup
from app.services.delivery_recovery_policy import missing_delivery_clause
from app.services.loyalty import void_loyalty_discount_on_refund
from app.services.order_target_service import renewal_service_labels
from app.services.orders import is_mutation_order_note
from app.services.payer_notify import notify_payer
from app.services.plan_change_notes import renewal_label
from app.services.shop_scope import assert_order_retry_in_scope
from app.services.trial_claims import release_trial_claim
from app.services.wallet import credit_wallet

logger = logging.getLogger(__name__)

STALE_AFTER = timedelta(minutes=10)
AUTO_REFUND_ACTOR = "auto-retry"
STUCK_STATUSES = (OrderStatus.PAID.value, OrderStatus.DELIVERING.value)
ORDER_NOT_FOUND = "سفارش پیدا نشد"
NOT_STUCK = "این سفارش دیگر گیرکرده نیست یا همین حالا در حال تحویل است؛ چند دقیقه بعد دوباره امتحان کنید"
MUTATION_MAY_BE_APPLIED = (
    "آخرین تلاشِ اعمال این تمدید یا بسته نتیجهٔ نامعلومی داشت و شاید در پاسارگارد اعمال شده باشد؛ "
    "بازگشت وجه انجام نشد. سرویس را در پنل بررسی کنید و بعد «تحویل دستی انجام شد» یا «بستن بدون بازگشت وجه» را بزنید"
)
APPLICATION_APPROVED = (
    "درخواست نمایندگیِ این سفارش تأیید شده و نمایندگی فعال است؛ بازگشت وجه انجام نشد. "
    "اگر لازم است، از «بستن بدون بازگشت وجه» استفاده کنید"
)
APPLICATION_IN_PROGRESS = (
    "حساب این درخواست در حال ساخت است و نتیجهٔ پاسارگارد هنوز معلوم نیست؛ بازگشت وجه انجام نشد. "
    "کمی بعد دوباره تلاش کنید"
)
OPEN_APPLICATION_STATUSES = (
    ResellerApplicationStatus.PENDING_PAYMENT.value,
    ResellerApplicationStatus.AWAITING_APPROVAL.value,
)

_NOT_REFUNDABLE = (ResellerApplicationStatus.APPROVED.value, ResellerApplicationStatus.PROVISIONING.value)


@dataclass(frozen=True, slots=True)
class Resolution:
    order_id: int
    user_id: int
    refunded: int
    shop_id: int | None


async def _load(session: AsyncSession, staff: dict, order_id: int) -> Order:
    order = await session.get(Order, int(order_id))
    if order is None:
        raise ValueError(ORDER_NOT_FOUND)
    assert_order_retry_in_scope(staff, order)
    return order


def mutation_may_be_applied(order: Order) -> bool:
    """A renewal or add-on whose last panel write may have gone through."""
    if not is_mutation_order_note(order.note):
        return False
    # ``delivered_at`` on an order that is not closed: what it bought is applied (paid_order_mark).
    if order.service_mutation_pending or order.delivered_at is not None:
        return True
    try:
        snapshot = json.loads(order.renewal_snapshot) if order.renewal_snapshot else None
    except ValueError:
        return True
    return isinstance(snapshot, dict) and bool(snapshot.get("target"))


async def _application(session: AsyncSession, order: Order) -> ResellerApplication | None:
    note = (order.note or "").strip()
    if not note.startswith("reseller_app:"):
        return None
    try:
        app_id = int(note.split(":", 1)[1])
    except ValueError:
        return None
    # Locked, so an approval cannot start between this look and the refund.
    return await session.get(ResellerApplication, app_id, with_for_update=True, populate_existing=True)


async def _assert_refund_safe(session: AsyncSession, order: Order) -> None:
    if mutation_may_be_applied(order):
        raise ValueError(MUTATION_MAY_BE_APPLIED)
    app = await _application(session, order)
    if app is not None and app.status == ResellerApplicationStatus.APPROVED.value:
        raise ValueError(_application_words(APPLICATION_APPROVED, app.shop_id))
    if app is not None and app.status == ResellerApplicationStatus.PROVISIONING.value:
        raise ValueError(APPLICATION_IN_PROGRESS)


async def _close_application(session: AsyncSession, order: Order, actor: str) -> None:
    """A closed application order leaves no application waiting for a payment it will not get."""
    app = await _application(session, order)
    if app is not None and app.status in OPEN_APPLICATION_STATUSES:
        app.status = ResellerApplicationStatus.CANCELLED.value
        app.admin_note = (app.admin_note or f"سفارش #{int(order.id)} از لیست تحویل ناموفق بسته شد ({actor})")[:2000]


async def _claim(session: AsyncSession, order: Order, new_status: str, now: datetime) -> None:
    await _claim_where(
        session, order, new_status, now,
        Order.status.in_(STUCK_STATUSES), Order.updated_at <= now - STALE_AFTER,
    )


async def _claim_where(session: AsyncSession, order: Order, new_status: str, now: datetime, *conditions) -> None:
    result = await session.execute(
        update(Order)
        .where(
            Order.id == int(order.id),
            missing_delivery_clause(),
            *conditions,
        )
        # A closed renewal or add-on no longer blocks other changes to its service.
        .values(status=new_status, service_mutation_pending=False, **delivered_stamp(new_status, now=now)),
        execution_options={"synchronize_session": False},
    )
    if result.rowcount != 1:
        await session.rollback()
        raise ValueError(NOT_STUCK)


async def _approved_payments(session: AsyncSession, order_id: int) -> list[Payment]:
    rows = await session.scalars(
        select(Payment).where(
            Payment.order_id == int(order_id),
            Payment.status == PaymentStatus.APPROVED.value,
            Payment.is_wallet_topup.is_(False),
        ).order_by(Payment.id)
    )
    return list(rows.all())


async def _close_failures(session: AsyncSession, order_id: int, now: datetime) -> None:
    await session.execute(
        update(DeliveryFailure)
        .where(DeliveryFailure.order_id == int(order_id), DeliveryFailure.resolved_at.is_(None))
        .values(resolved_at=now),
        execution_options={"synchronize_session": False},
    )


def _note(payment: Payment | None, text: str) -> None:
    if payment is not None:
        payment.review_note = f"{(payment.review_note or '').strip()} | {text}".strip(" |")[:2000]


async def cancel_and_refund(session: AsyncSession, staff: dict, order_id: int, *, actor: str, now: datetime | None = None) -> Resolution:
    """Cancel the order and return what was paid for it to the customer's wallet (once)."""
    now = now or datetime.now(timezone.utc)
    order = await _load(session, staff, order_id)
    return await _refund_claimed(
        session, order, actor=actor, now=now,
        claim=lambda: _claim(session, order, OrderStatus.CANCELLED.value, now),
    )


async def refund_undelivered_order(session: AsyncSession, order: Order, *, now: datetime) -> Resolution:
    """Automatic refund after the retry job gave up: same checks and ledger as the staff refund.

    The claim needs the order still PAID (a DELIVERING one may be mid-write) and no panel
    write in doubt; it is atomic, so a staff action or a second job run changes it once.
    """
    return await _refund_claimed(
        session, order, actor=AUTO_REFUND_ACTOR, now=now,
        claim=lambda: _claim_where(
            session, order, OrderStatus.CANCELLED.value, now,
            Order.status == OrderStatus.PAID.value, Order.service_mutation_pending.is_(False),
        ),
    )


async def refund_closed_application(session: AsyncSession, app: ResellerApplication, *, reason: str) -> int:
    """Return the fee of an application that will not be served to the applicant's wallet, once.

    The fee order is already «delivered» while a paid application waits for review, so it is on
    no stuck list. Nothing is committed: the caller closes the application in the same transaction.
    """
    if not app.order_id:
        return 0
    order_id = int(app.order_id)
    claim = await session.execute(
        update(Order)
        .where(
            Order.id == order_id,
            Order.note == f"reseller_app:{int(app.id)}",
            Order.status.in_((OrderStatus.PAID.value, OrderStatus.DELIVERED.value)),
        )
        .values(status=OrderStatus.CANCELLED.value)
        .execution_options(synchronize_session=False)
    )
    if claim.rowcount != 1:
        return 0
    payments = await _approved_payments(session, order_id)
    amount = sum(max(0, int(p.amount or 0)) for p in payments)
    if amount > 0:
        user = await session.get(BotUser, int(app.user_id))
        if user is None:
            raise ValueError(ORDER_NOT_FOUND)
        await credit_wallet(
            session, user, amount, f"بازگشت هزینه درخواست {'پنل فروش' if app.shop_id else 'نمایندگی'} #{int(app.id)}",
            shop_id=int(app.shop_id) if app.shop_id is not None else None, commit=False,
        )
    _note(payments[-1] if payments else None, f"refunded {amount} to wallet: {reason}")
    await _close_failures(session, order_id, datetime.now(timezone.utc))
    return amount


async def _refund_claimed(
    session: AsyncSession, order: Order, *, actor: str, now: datetime, claim: Callable[[], Awaitable[None]],
) -> Resolution:
    order_id = int(order.id)
    await _assert_refund_safe(session, order)
    user_id, shop_id = int(order.user_id), (int(order.reseller_id) if order.reseller_id else None)
    payments = await _approved_payments(session, order_id)
    amount = sum(max(0, int(p.amount or 0)) for p in payments)
    await claim()
    await _close_application(session, order, actor)
    # Nothing was delivered, so a trial is the customer's to take again.
    await release_trial_claim(session, order)
    if amount > 0:
        user = await session.get(BotUser, user_id)
        if user is None:
            await session.rollback()
            raise ValueError(ORDER_NOT_FOUND)
        await credit_wallet(session, user, amount, f"بازگشت وجه سفارش #{int(order_id)} (تحویل انجام نشد)", shop_id=shop_id, commit=False)
    await void_loyalty_discount_on_refund(session, order)
    _note(payments[-1] if payments else None, f"refunded {amount} to wallet by {actor}")
    await _close_failures(session, order_id, now)
    await session.commit()
    logger.info("stuck order %s cancelled and refunded amount=%s by=%s", order_id, amount, actor)
    return Resolution(order_id=int(order_id), user_id=user_id, refunded=amount, shop_id=shop_id)


async def mark_delivered_manually(session: AsyncSession, staff: dict, order_id: int, *, actor: str, now: datetime | None = None) -> Resolution:
    """Record that the admin delivered the service by hand; no money moves."""
    now = now or datetime.now(timezone.utc)
    order = await _load(session, staff, order_id)
    user_id, shop_id = int(order.user_id), (int(order.reseller_id) if order.reseller_id else None)
    payments = await _approved_payments(session, order_id)
    await _claim(session, order, OrderStatus.DELIVERED.value, now)
    _note(payments[-1] if payments else None, f"delivered manually, confirmed by {actor}")
    await _close_failures(session, order_id, now)
    await session.commit()
    logger.info("stuck order %s marked delivered manually by=%s", order_id, actor)
    return Resolution(order_id=int(order_id), user_id=user_id, refunded=0, shop_id=shop_id)


async def close_without_refund(session: AsyncSession, staff: dict, order_id: int, *, actor: str, now: datetime | None = None) -> Resolution:
    """Cancel the order and take it off the list without moving money (already settled elsewhere)."""
    now = now or datetime.now(timezone.utc)
    order = await _load(session, staff, order_id)
    user_id, shop_id = int(order.user_id), (int(order.reseller_id) if order.reseller_id else None)
    payments = await _approved_payments(session, order_id)
    await _claim(session, order, OrderStatus.CANCELLED.value, now)
    await _close_application(session, order, actor)
    _note(payments[-1] if payments else None, f"closed without refund by {actor}")
    await _close_failures(session, order_id, now)
    await session.commit()
    logger.info("stuck order %s closed without refund by=%s", order_id, actor)
    return Resolution(order_id=int(order_id), user_id=user_id, refunded=0, shop_id=shop_id)


@dataclass(frozen=True, slots=True)
class StuckReason:
    kind: str  # «خرید» / «تمدید» / ...
    reason: str
    can_refund: bool
    service: str | None = None  # the renewed service, so a customer's several services are not confused


APPLICATION_REASONS = {
    ResellerApplicationStatus.PENDING_PAYMENT.value: "پرداخت شده ولی درخواست نمایندگی هنوز «در انتظار پرداخت» مانده است",
    ResellerApplicationStatus.AWAITING_APPROVAL.value: "پرداخت شده؛ درخواست نمایندگی منتظر تأیید یا ساخت حساب است",
    ResellerApplicationStatus.PROVISIONING.value: "پرداخت شده؛ نتیجهٔ ساخت یا تمدید در پاسارگارد هنوز معلوم نیست",
    ResellerApplicationStatus.APPROVED.value: "درخواست نمایندگی تأیید شده ولی سفارش بسته نشده است",
    ResellerApplicationStatus.REJECTED.value: "درخواست نمایندگی رد شده ولی پول آن برنگشته است",
    ResellerApplicationStatus.CANCELLED.value: "درخواست نمایندگی لغو شده ولی پول آن برنگشته است",
}


def _application_words(text: str, shop_id: int | None) -> str:
    """A request to a shop is for being its sub-representative, not a representative of the platform."""
    return text.replace("نمایندگی", "زیرمجموعه") if shop_id else text


def _order_kind(order: Order) -> str:
    note = (order.note or "").strip()
    if note.startswith("renew:"):
        return renewal_label(note, renewal="تمدید")
    if note.startswith("svc_addon:"):
        return "بستهٔ افزودنی"
    if note.startswith("reseller_app:"):
        return _application_words("درخواست نمایندگی", order.reseller_id)
    if note.startswith("res_cap:"):
        return "ظرفیت نمایندگی"
    if note.startswith("res_pkg:"):
        return "تمدید پلن نمایندگی"
    return "خرید سرویس"


def _reason_text(order: Order, app: ResellerApplication | None) -> str:
    note = (order.note or "").strip()
    if note.startswith("reseller_app:"):
        reason = APPLICATION_REASONS.get(app.status if app else "", "درخواست نمایندگیِ این سفارش پیدا نشد")
        return _application_words(reason, order.reseller_id)
    if is_mutation_order_note(note):
        if mutation_may_be_applied(order):
            return "آخرین تلاش برای اعمال در پاسارگارد نتیجهٔ نامعلومی داشت"
        if note.startswith("res_cap:"):
            return "پرداخت شده ولی ظرفیت روی ادمین نماینده اعمال نشد"
        if note.startswith("res_pkg:"):
            return "پرداخت شده ولی تمدید پلن روی ادمین نماینده اعمال نشد"
        if order.service_id is None:
            return "سرویسی که باید تمدید یا افزوده شود دیگر وجود ندارد (حذف یا لغو شده)"
        return "پرداخت شده ولی هنوز در پاسارگارد اعمال نشده است (مثلاً پنل در دسترس نبود)"
    if order.status == OrderStatus.DELIVERING.value:
        return "ساخت سرویس شروع شد ولی تمام نشد"
    return "پرداخت شده ولی سرویسی ساخته نشد"


async def describe_stuck_orders(session: AsyncSession, orders: list[Order]) -> dict[int, StuckReason]:
    """Plain reason, kind and refund availability per stuck order (one query for applications)."""
    app_ids: dict[int, int] = {}
    for order in orders:
        note = (order.note or "").strip()
        if note.startswith("reseller_app:") and note.split(":", 1)[1].isdigit():
            app_ids[int(order.id)] = int(note.split(":", 1)[1])
    apps: dict[int, ResellerApplication] = {}
    if app_ids:
        rows = await session.scalars(select(ResellerApplication).where(ResellerApplication.id.in_(set(app_ids.values()))))
        apps = {int(a.id): a for a in rows}
    services = await renewal_service_labels(session, orders)
    out: dict[int, StuckReason] = {}
    for order in orders:
        app = apps.get(app_ids.get(int(order.id), 0))
        out[int(order.id)] = StuckReason(
            kind=_order_kind(order),
            reason=_reason_text(order, app),
            can_refund=not mutation_may_be_applied(order)
            and not (app is not None and app.status in _NOT_REFUNDABLE),
            service=services.get(int(order.id)),
        )
    return out


async def count_still_stuck(session: AsyncSession, order_ids: list[int]) -> int:
    """How many of these orders are still paid without a service (they stay in the stuck list)."""
    if not order_ids:
        return 0
    return int(
        await session.scalar(
            select(func.count()).select_from(Order).where(
                Order.id.in_([int(i) for i in order_ids]), Order.status.in_(STUCK_STATUSES), missing_delivery_clause()
            )
        )
        or 0
    )


REFUND_NOTICE_TITLE = "↩️ بازگشت وجه"


async def tell_customer_refunded(session: AsyncSession, result: Resolution) -> None:
    """Tell the customer that a cancelled stuck order returned money to the wallet."""
    if result.refunded <= 0:
        return
    await notify_payer(
        session, result.user_id, title=REFUND_NOTICE_TITLE,
        body=f"سفارش #{result.order_id} به‌دلیل انجام‌نشدن تحویل لغو شد و {result.refunded:,} به کیف پول شما برگشت.",
        shop_id=result.shop_id,
        reply_markup=customer_notice_markup(wallet=True, support=True),
    )
