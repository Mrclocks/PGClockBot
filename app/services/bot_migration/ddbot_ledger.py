"""Purchases and payments of ddbot.

An invoice says what was bought and a payment says how money came in. A direct purchase has both, so the payment
counts as money put in the wallet and the invoice as money taken out of it, like a purchase here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.db.models import PaymentMethod
from app.services.bot_migration.ddbot_money import Money, decimal_value
from app.services.bot_migration.mysql_dump import Row
from app.services.bot_migration.source_data import (
    SourceData,
    SourceOrder,
    SourceService,
    SourceTopup,
    clean,
    past_moment,
    pick,
    telegram_id,
    toman,
    whole,
)

_Rows = Mapping[str, list[Row]]

_PAID = "paid"
_PURCHASE = "subscription_purchase"
_PLAN_SALES = {_PURCHASE: "purchase", "subscription_renewal": "renewal"}
_SALES = {**_PLAN_SALES, "custom_product": "addon"}
_REWARDS = frozenset({"commission_reward", "luck_prize"})
_TOPUP = "wallet_topup"
_OF_REPRESENTATIVES = "reseller_"  # every invoice of a reseller's bot or panel starts with this
_CLOSED = frozenset({"cancelled", "expired"})
_METHODS = {
    "card_to_card": PaymentMethod.CARD, "manual_crypto": PaymentMethod.CRYPTO,
    "plisio": PaymentMethod.CRYPTO, "tronado": PaymentMethod.CRYPTO, "nowpayments": PaymentMethod.CRYPTO,
    "swapwallet": PaymentMethod.CRYPTO, "tonpays": PaymentMethod.CRYPTO, "tonpays_custom": PaymentMethod.CRYPTO,
    "tgstars": PaymentMethod.STARS,
}
# The customer sends a receipt and a person decides.
_BY_RECEIPT = frozenset({"card_to_card", "manual_crypto", "custom"})
_RECEIPT_WAIT = timedelta(days=2)
_HOURS_IN_DAY = 24


def utc(raw: object) -> datetime | None:
    """A ``timestamp`` column: database exports write these in UTC, not in the time of the shop."""
    return past_moment(raw, zone=timezone.utc)


def text_of(row: Row, column: str) -> str:
    return clean(row.get(column)).lower()


def days_of(row: Row) -> tuple[int, bool]:
    """The period in days, 0 for no end, and whether it is exact: part of a day counts as a whole one."""
    period = max(0, whole(row.get("product_expiry")))
    if text_of(row, "product_expiry_unit") != "hour":
        return period, True
    return -(-period // _HOURS_IN_DAY), period % _HOURS_IN_DAY == 0


def _name_key(row: Row) -> tuple[str, str]:
    """Who and which panel user; the way to a service whose id the invoice lacks."""
    return clean(row.get("user_id")), text_of(row, "username")


@dataclass(slots=True)
class _Services:
    """Finds the service an invoice is about."""

    by_id: dict[str, SourceService]
    by_name: dict[tuple[str, str], SourceService]

    def of(self, row: Row) -> SourceService | None:
        return self.by_id.get(clean(row.get("subscription_id"))) or self.by_name.get(_name_key(row))


def _services(data: SourceData) -> _Services:
    return _Services(
        {service.ref: service for service in data.services},
        {(str(service.owner_id), service.username.lower()): service for service in data.services},
    )


def _invoice_amount(row: Row, money: Money) -> int:
    """What the customer paid; the columns of newer releases first, then the price less the discount."""
    if total := money.paid(row.get("total_amount")):
        return total
    charged = money.paid(row.get("payable_amount"), row.get("balance_amount"))
    quantity = max(1, whole(row.get("buy_quantity"), 1))
    if charged and quantity > 1:
        return charged
    # Older releases left the part paid from the wallet out of the payable amount.
    return max(charged, money.paid(decimal_value(row.get("product_price")) * quantity - decimal_value(row.get("discount"))))


@dataclass(slots=True)
class _Invoices:
    """What the invoices said, for the payments and the services read beside them."""

    money: Money
    services: _Services
    settled: set[str]  # invoices a finished payment belongs to
    newest: dict[str, Row] = field(default_factory=dict)  # service -> the newest paid invoice of a plan
    first: dict[str, Row] = field(default_factory=dict)  # service -> the paid invoice it was bought with
    gone: set[tuple[str, str]] = field(default_factory=set)
    bought: set[str] = field(default_factory=set)  # services with an invoice of any kind


def _sale(row: Row, kind: str, invoices: _Invoices, data: SourceData) -> None:
    owner, ref = telegram_id(row.get("user_id")), clean(row.get("id"), limit=32)
    if owner is None:
        data.leave_out("orphan_history", "فاکتور پرداخت‌شده بدون خریدار مشخص")
        return
    service, amount = invoices.services.of(row), _invoice_amount(row, invoices.money)
    if service is not None and service.is_trial and amount == 0:
        data.leave_out("service_events", "فاکتور سرویس تست؛ خرید نبود")
        return
    if service is None and kind != "addon" and text_of(row, "username"):
        invoices.gone.add(_name_key(row))
    data.orders.append(SourceOrder(
        ref=ref, kind=kind, owner_id=owner, amount=amount, at=utc(pick(row, "confirmation_time", "creation_date")),
        service_ref=service.ref if service else None, product_name=clean(row.get("product_name"), limit=200),
        plan_code="" if kind == "addon" else clean(row.get("product_id"), limit=64),
    ))


def _paid_invoice(row: Row, kind: str, invoices: _Invoices, data: SourceData) -> None:
    if kind in _SALES:
        _sale(row, _SALES[kind], invoices, data)
    elif kind.startswith(_OF_REPRESENTATIVES):
        data.leave_out("rep_charges", "فاکتور ربات یا پنل نماینده؛ فروش به مشتری نبود و در موجودی فعلی حساب شده است")
    elif kind in _REWARDS:
        data.leave_out("admin_adjustments", "جایزه یا پاداش معرفی؛ خرید نبود")
    elif kind != _TOPUP:
        data.report("unknown_status", clean(row.get("id"), limit=32), f"فاکتور پرداخت‌شده از نوع ناشناختهٔ «{kind[:40]}» بود")
    elif clean(row.get("id")) not in invoices.settled:
        data.leave_out("admin_adjustments", "شارژ کیف پول بدون پرداخت ثبت‌شده؛ در موجودی فعلی حساب شده است")


def _open_invoice(row: Row, kind: str, status: str, invoices: _Invoices, data: SourceData) -> None:
    """An invoice that was not paid in full, or not finished."""
    subject = clean(row.get("username"), limit=128) or clean(row.get("id"), limit=32)
    told = f"فاکتور {clean(row.get('id'), limit=32)} به مبلغ {toman(_invoice_amount(row, invoices.money))} (کاربر {clean(row.get('user_id'), limit=32)})"
    if status == "processing":
        data.report("order_in_doubt", subject, f"{told} نیمه‌کاره مانده بود؛ ببینید سرویسش ساخته شده یا نه")
    elif status not in _CLOSED and status != "unpaid":
        data.report("unknown_status", subject, f"{told} وضعیت ناشناخته داشت: «{status[:40]}»")
    elif kind in _SALES and clean(row.get("id")) in invoices.settled:
        data.report("order_in_doubt", subject, f"{told} پولش رسیده بود ولی فاکتورش باز یا لغو مانده بود؛ ببینید پولش به کیف پول برگشته یا نه")
    else:
        data.leave_out("unpaid_orders", "فاکتور پرداخت نشده، لغو یا منقضی شده بود")


def _read_invoices(rows: list[Row], invoices: _Invoices, data: SourceData) -> None:
    for row in sorted(rows, key=lambda row: whole(row.get("id"))):
        kind, status = text_of(row, "type"), text_of(row, "status")
        if status != _PAID:
            _open_invoice(row, kind, status, invoices, data)
            continue
        if service := invoices.services.of(row):
            invoices.bought.add(service.ref)
            # A reward of extra traffic and a product delivered by hand are no new plan.
            if kind in _PLAN_SALES or clean(row.get("product_id")):
                invoices.newest[service.ref] = row
            if kind == _PURCHASE:
                invoices.first.setdefault(service.ref, row)
        _paid_invoice(row, kind, invoices, data)
    data.report_many("removed_services", len(invoices.gone), "در ربات قبلی حذف شده بود؛ فقط سابقهٔ خریدش می‌آید")


def _bulk_code(row: Row) -> str:
    return clean(row.get("bulk_code"), limit=64)


def _sold_terms(subscriptions: list[Row], invoices: _Invoices, data: SourceData) -> None:
    """What each service was sold as. Services bought together share the one invoice of their purchase, not a renewal."""
    bulks = {_bulk_code(row): invoices.first[ref] for row in subscriptions if (ref := clean(row.get("id"))) in invoices.first}
    siblings = {clean(row.get("id")): bulks.get(_bulk_code(row)) for row in subscriptions if _bulk_code(row)}
    unpriced = 0
    for service in data.services:
        row = invoices.newest.get(service.ref) or siblings.get(service.ref)
        if row is not None:
            # A test account somebody paid for later is an ordinary service.
            service.is_trial = service.is_trial and _invoice_amount(row, invoices.money) == 0
            service.plan_code = clean(row.get("product_id"), limit=64)
            service.product_name = clean(row.get("product_name"), limit=200)
            if row.get("product_traffic") is not None:
                service.volume_gb = float(max(decimal_value(row.get("product_traffic")), 0))
            service.duration_days, _ = days_of(row)
            service.price = invoices.money.paid(row.get("product_price"))
        elif service.ref not in invoices.bought and not service.is_trial:
            unpriced += 1
            data.orders.append(SourceOrder(
                ref=f"service-{service.ref}", kind="unpriced", owner_id=service.owner_id, amount=0, at=service.created_at,
                service_ref=service.ref,
            ))
    data.report_many("unpriced_orders", unpriced, "فاکتوری در ربات قبلی نداشت؛ خرید بدون مبلغ ثبت می‌شود")


def _is_waiting(row: Row, receipts: set[str], newest: datetime | None) -> bool:
    """An open payment somebody may have sent a receipt for; the bot itself does not mark these."""
    if clean(row.get("id")) in receipts:
        return True
    created = utc(pick(row, "created_at", "payment_time"))
    is_recent = created is not None and newest is not None and newest - created <= _RECEIPT_WAIT
    return text_of(row, "gw_type") in _BY_RECEIPT and is_recent


def _paid_payment(row: Row, owner: int, amount: int, data: SourceData) -> None:
    if amount <= 0:
        data.leave_out("unpriced_payments", "پرداخت ارزی که معادل تومانی‌اش ثبت نشده بود؛ در موجودی فعلی حساب شده است")
        return
    data.topups.append(SourceTopup(
        ref=f"payment-{clean(row.get('id'), limit=32)}", owner_id=owner, amount=amount,
        at=utc(pick(row, "payment_time", "created_at")), method=_METHODS.get(text_of(row, "gw_type"), PaymentMethod.PSP).value,
    ))


def _read_payments(rows: _Rows, money: Money, data: SourceData) -> None:
    receipts = {clean(row.get("payment_id")) for row in rows["payment_ai_analysis"]}
    newest = max((at for row in rows["payment"] if (at := utc(pick(row, "created_at", "payment_time")))), default=None)
    for row in rows["payment"]:
        owner, status, amount = telegram_id(row.get("user_id")), text_of(row, "payment_status"), money.of_payment(row)
        told = f"پرداخت {clean(row.get('id'), limit=32)} به مبلغ {toman(amount)}"
        if owner is None:
            data.leave_out("orphan_history", "پرداخت بدون کاربر معتبر")
        elif status == _PAID:
            _paid_payment(row, owner, amount, data)
        elif status in {"rejected", "expired"}:
            data.leave_out("failed_payments", "پرداخت ردشده یا منقضی بود")
        elif status != "unpaid":
            data.report("unknown_status", owner, f"{told} وضعیت نامعلوم داشت: «{status[:40]}»")
        elif _is_waiting(row, receipts, newest):
            data.report("pending_payment", owner, f"{told} هنوز تأیید نشده بود؛ اگر رسید فرستاده، خودتان کیف پولش را شارژ کنید")
        else:
            data.leave_out("open_invoices", "پرداخت باز مانده بود و پولش نرسیده بود")


def _waiting_work(rows: _Rows, money: Money, data: SourceData) -> None:
    """Paid things the old bot had still to do."""
    invoices = {clean(row.get("id")): row for row in rows["invoice"]}
    products = {clean(row.get("id")): clean(row.get("product_name"), limit=128) for row in rows["product"]}
    for row in rows["reserve"]:
        invoice = invoices.get(clean(row.get("invoice_id")))
        paid = f" و {toman(_invoice_amount(invoice, money))} پرداخت شده بود" if invoice else ""
        name = products.get(clean(row.get("product_id"))) or "نامعلوم"
        data.report("queued_renewal", clean(row.get("username"), limit=128), f"تمدید با پلن «{name}» در صف بود{paid}؛ دستی اعمال کنید")
    for row in rows["panel_queue"]:
        if text_of(row, "type") == "add_user":
            data.report("order_in_doubt", clean(row.get("user_id"), limit=32) or "-", "ساخت سرویسش در صف پنل مانده بود؛ دستی بسازید")
        else:
            data.leave_out("service_events", "کار مانده در صف پنل مثل حذف، خاموش‌کردن یا پیام")


def read_ledger(rows: _Rows, money: Money, data: SourceData) -> None:
    """Add the orders and payments, and tell every service what it was sold as. The services must be read already."""
    settled = {clean(row.get("invoice_id")) for row in rows["payment"] if text_of(row, "payment_status") == _PAID} - {""}
    invoices = _Invoices(money, _services(data), settled)
    _read_invoices(rows["invoice"], invoices, data)
    _sold_terms(rows["subscription"], invoices, data)
    _read_payments(rows, money, data)
    _waiting_work(rows, money, data)
