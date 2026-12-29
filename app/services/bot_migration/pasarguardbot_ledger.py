"""Purchases of PasarguardBot, read from its wallet ledger.

The bot keeps no order table: a sale is a debit of the wallet that names the service. Releases before the ledger
left no trace of the price, so a service without a debit counts as bought, with no amount made up for it.
"""

from __future__ import annotations

from collections import defaultdict

from app.services.bot_migration.mysql_dump import Row
from app.services.bot_migration.source_data import (
    SourceData,
    SourceOrder,
    SourceService,
    clean,
    paid_amount,
    past_moment,
    telegram_id,
    whole,
)

LEDGER_COLUMNS = {"id", "user_id", "delta", "reason", "ref_id", "created_at"}
_ORDER_KINDS = {"purchase": "purchase", "renew": "renewal", "extra_volume": "addon", "extra_time": "addon"}
_REFUND = "refund"
_TOPUPS = "topup_"  # these have a row of their own in the payment tables
_REPRESENTATIVE = "reseller_"


def _order(row: Row, kind: str, owner: int, services: dict[str, SourceService]) -> SourceOrder:
    username = clean(row.get("ref_id"), limit=128)
    service = services.get(username.lower())
    return SourceOrder(
        ref=f"ledger-{clean(row.get('id'), limit=32)}", kind=kind, owner_id=owner, amount=paid_amount(-whole(row.get("delta"))),
        at=past_moment(row.get("created_at")), service_ref=service.ref if service else None,
    )


def _leave_out(reason: str, data: SourceData) -> None:
    if reason.startswith(_REPRESENTATIVE):
        data.leave_out("rep_charges", "کسر یا برگشت موجودی نماینده بابت فروش یا پنلش؛ در موجودی فعلی حساب شده است")
    elif not reason.startswith(_TOPUPS):
        data.leave_out("admin_adjustments", "هدیه، جایزه، برگشت پول یا تنظیم ادمین؛ در موجودی فعلی حساب شده است")


def read_ledger(rows: list[Row], data: SourceData) -> None:
    """Add the orders of the ledger, then one without an amount for every paid service the ledger never saw."""
    services = {service.username.lower(): service for service in data.services}
    open_orders: defaultdict[tuple[int, str], list[SourceOrder]] = defaultdict(list)
    for row in sorted(rows, key=lambda row: whole(row.get("id"))):
        owner, reason, delta = telegram_id(row.get("user_id")), clean(row.get("reason")).lower(), whole(row.get("delta"))
        if owner is None:
            data.leave_out("orphan_history", "ردیف کیف پول بدون کاربر معتبر")
            continue
        subject = (owner, clean(row.get("ref_id"), limit=128).lower())
        kind = _ORDER_KINDS.get(reason)
        if kind is not None and delta < 0:
            open_orders[subject].append(_order(row, kind, owner, services))
        elif reason == _REFUND and _take_back(open_orders[subject], delta):
            data.leave_out("refunded_orders", "ساخت یا تمدید ناموفق بود و پولش همان موقع برگشت")
        else:
            _leave_out(reason, data)
    orders = [order for subject in open_orders.values() for order in subject]
    data.orders.extend(orders)
    _unpriced(data, {order.service_ref for order in orders if order.kind == "purchase"})


def _take_back(orders: list[SourceOrder], amount: int) -> bool:
    """Drop the newest charge this refund undoes."""
    for index in range(len(orders) - 1, -1, -1):
        if orders[index].amount == amount:
            del orders[index]
            return True
    return False


def _unpriced(data: SourceData, bought: set[str | None]) -> None:
    missing = [service for service in data.services if not service.is_trial and service.ref not in bought]
    data.orders.extend(
        SourceOrder(ref=service.ref, kind="unpriced", owner_id=service.owner_id, amount=0, at=service.created_at,
                    service_ref=service.ref)
        for service in missing
    )
    data.report_many("unpriced_orders", len(missing), "مبلغ خریدش در ربات قبلی ثبت نشده بود؛ خرید بدون مبلغ ثبت می‌شود")
