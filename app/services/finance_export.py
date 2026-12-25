"""Finance exports: orders, payments and wallet transactions of one shop as CSV or Excel.

Every dataset is read for one shop (``None`` = the platform) and one date range, in keyset pages
with a hard row cap, so an export never loads a whole table. Cells are typed: numbers stay
numbers (a negative balance is still a number), and any text that a spreadsheet would run as a
formula is neutralised. Card numbers, receipts, links and tokens are never part of a dataset.
"""

from __future__ import annotations

import csv
import importlib.util
import io
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, Payment, WalletTransaction
from app.services.jalali_date import gregorian_to_jalali
from app.services.numbers import to_fa_digits
from app.services.shop_scope import payment_shop_clause

DISPLAY_ZONE = ZoneInfo("Asia/Tehran")
PAGE_SIZE = 2000
MAX_ROWS = 100_000
MAX_RANGE_DAYS = 366
FORMATS = ("csv", "xlsx")
EXCEL_PACKAGE = "openpyxl"
EXCEL_UNAVAILABLE = (
    "ساخت فایل اکسل روی این سرور هنوز ممکن نیست چون پکیج آن نصب نشده است؛ سرور بعد از راه‌اندازی "
    "خودش آن را نصب می‌کند. فعلاً خروجی CSV بگیرید یا یک‌بار از ترمینال سرور «pgclock update» را بزنید."
)
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
TEXT_MAX = 255

KIND_INT = "int"
KIND_TEXT = "text"
KIND_TIME = "time"


@dataclass(frozen=True, slots=True)
class Column:
    header: str
    kind: str


@dataclass(frozen=True, slots=True)
class Dataset:
    key: str
    title: str
    # The choice button's label; short enough for three buttons in a row on a 320px phone.
    label: str
    # The shop permission the dataset needs, on top of the export permission.
    perm: str
    columns: tuple[Column, ...]
    query: Callable[[int | None, datetime, datetime], Select]
    row: Callable[[object], tuple]
    id_column: object


@dataclass(frozen=True, slots=True)
class ExportRequest:
    dataset: Dataset
    shop_id: int | None
    start: datetime
    end: datetime
    file_format: str

    @property
    def filename(self) -> str:
        day = self.start.astimezone(DISPLAY_ZONE).date().isoformat()
        last = (self.end - timedelta(seconds=1)).astimezone(DISPLAY_ZONE).date().isoformat()
        return f"{self.dataset.key}-{day}-{last}.{self.file_format}"


def _shop_clause(column, shop_id: int | None):
    return column.is_(None) if shop_id is None else column == int(shop_id)


def _orders_query(shop_id: int | None, start: datetime, end: datetime) -> Select:
    return (
        select(Order, BotUser.telegram_id, BotUser.username)
        .outerjoin(BotUser, BotUser.id == Order.user_id)
        .where(_shop_clause(Order.reseller_id, shop_id), Order.created_at >= start, Order.created_at < end)
    )


def _order_row(item) -> tuple:
    order, telegram_id, username = item
    return (
        int(order.id), order.created_at, order.delivered_at, int(order.user_id), telegram_id, username,
        order.status, order.payment_method, int(order.quantity or 1), int(order.amount or 0),
        int(order.discount_amount or 0), int(order.random_discount_amount or 0), order.discount_code,
        order.plan_id, order.service_id,
    )


def _payments_query(shop_id: int | None, start: datetime, end: datetime) -> Select:
    return (
        select(Payment, BotUser.telegram_id, BotUser.username)
        .outerjoin(Order, Order.id == Payment.order_id)
        .outerjoin(BotUser, BotUser.id == Payment.user_id)
        .where(payment_shop_clause(shop_id), Payment.created_at >= start, Payment.created_at < end)
    )


def _payment_row(item) -> tuple:
    payment, telegram_id, username = item
    return (
        int(payment.id), payment.created_at, int(payment.user_id), telegram_id, username,
        "شارژ کیف پول" if payment.is_wallet_topup else "سفارش", payment.order_id, payment.method,
        payment.status, int(payment.amount or 0), payment.review_note,
    )


def _wallet_query(shop_id: int | None, start: datetime, end: datetime) -> Select:
    return (
        select(WalletTransaction, BotUser.telegram_id, BotUser.username)
        .outerjoin(BotUser, BotUser.id == WalletTransaction.user_id)
        .where(_shop_clause(WalletTransaction.reseller_id, shop_id),
               WalletTransaction.created_at >= start, WalletTransaction.created_at < end)
    )


def _wallet_row(item) -> tuple:
    row, telegram_id, username = item
    return (
        int(row.id), row.created_at, int(row.user_id), telegram_id, username,
        int(row.amount or 0), int(row.balance_after or 0), row.reason,
    )


_WHO = (Column("شناسهٔ کاربر", KIND_INT), Column("آیدی تلگرام", KIND_INT), Column("نام کاربری", KIND_TEXT))

DATASETS: dict[str, Dataset] = {
    dataset.key: dataset
    for dataset in (
        Dataset(
            key="orders", title="سفارش‌ها", label="سفارش‌ها", perm="orders",
            columns=(
                Column("شماره سفارش", KIND_INT), Column("زمان ثبت", KIND_TIME), Column("زمان تحویل", KIND_TIME),
                *_WHO, Column("وضعیت", KIND_TEXT), Column("روش پرداخت", KIND_TEXT), Column("تعداد", KIND_INT),
                Column("مبلغ", KIND_INT), Column("تخفیف", KIND_INT), Column("تخفیف تصادفی", KIND_INT),
                Column("کد تخفیف", KIND_TEXT), Column("شناسهٔ پلن", KIND_INT), Column("شناسهٔ سرویس", KIND_INT),
            ),
            query=_orders_query, row=_order_row, id_column=Order.id,
        ),
        Dataset(
            key="payments", title="پرداخت‌ها", label="پرداخت‌ها", perm="payments",
            columns=(
                Column("شماره پرداخت", KIND_INT), Column("زمان", KIND_TIME), *_WHO, Column("نوع", KIND_TEXT),
                Column("شماره سفارش", KIND_INT), Column("روش", KIND_TEXT), Column("وضعیت", KIND_TEXT),
                Column("مبلغ", KIND_INT), Column("یادداشت بررسی", KIND_TEXT),
            ),
            query=_payments_query, row=_payment_row, id_column=Payment.id,
        ),
        Dataset(
            key="wallet", title="تراکنش‌های کیف پول", label="کیف پول", perm="payments",
            columns=(
                Column("شماره تراکنش", KIND_INT), Column("زمان", KIND_TIME), *_WHO, Column("مبلغ", KIND_INT),
                Column("موجودی بعد", KIND_INT), Column("شرح", KIND_TEXT),
            ),
            query=_wallet_query, row=_wallet_row, id_column=WalletTransaction.id,
        ),
    )
}


def _day_start(value: str, field: str) -> datetime:
    try:
        day = date.fromisoformat(str(value).strip())
    except ValueError:
        raise ValueError(f"{field} نامعتبر است") from None
    return datetime.combine(day, time.min, tzinfo=DISPLAY_ZONE).astimezone(timezone.utc)


def parse_export_request(
    *, dataset: str, start: str, end: str, file_format: str, shop_id: int | None, now: datetime | None = None,
) -> ExportRequest:
    """Validate the form; ``end`` is the last day included. Raises ``ValueError`` with a safe message."""
    chosen = DATASETS.get(str(dataset or ""))
    if chosen is None:
        raise ValueError("نوع خروجی نامعتبر است")
    if file_format not in FORMATS:
        raise ValueError("قالب فایل نامعتبر است")
    if file_format == "xlsx" and not excel_available():
        raise ValueError(EXCEL_UNAVAILABLE)
    first = _day_start(start, "تاریخ شروع")
    after_last = _day_start(end, "تاریخ پایان") + timedelta(days=1)
    now = now or datetime.now(timezone.utc)
    if after_last <= first:
        raise ValueError("تاریخ پایان باید بعد از تاریخ شروع باشد")
    if after_last - first > timedelta(days=MAX_RANGE_DAYS):
        raise ValueError(f"بازهٔ خروجی حداکثر {to_fa_digits(MAX_RANGE_DAYS)} روز است")
    if first > now:
        raise ValueError("تاریخ شروع در آینده است")
    return ExportRequest(chosen, shop_id, first, after_last, file_format)


async def export_rows(session: AsyncSession, request: ExportRequest) -> AsyncIterator[tuple]:
    """The dataset's rows in id order, page by page, never more than ``MAX_ROWS``."""
    dataset, last_id, sent = request.dataset, 0, 0
    while sent < MAX_ROWS:
        page = (await session.execute(
            dataset.query(request.shop_id, request.start, request.end)
            .where(dataset.id_column > last_id)
            .order_by(dataset.id_column)
            .limit(min(PAGE_SIZE, MAX_ROWS - sent))
        )).all()
        if not page:
            return
        for item in page:
            yield dataset.row(item)
        sent += len(page)
        last_id = int(dataset.row(page[-1])[0])


def jalali_time(value: datetime) -> str:
    local = (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(DISPLAY_ZONE)
    jy, jm, jd = gregorian_to_jalali(local.year, local.month, local.day)
    return f"{jy:04d}/{jm:02d}/{jd:02d} {local:%H:%M}"


def safe_cell(value: object, kind: str) -> object:
    """A typed cell: whole numbers stay numbers, times read as Tehran Jalali, text cannot be a formula."""
    if value is None:
        return ""
    if kind == KIND_INT and isinstance(value, int) and not isinstance(value, bool):
        return value
    if kind == KIND_TIME and isinstance(value, datetime):
        return jalali_time(value)
    text = " ".join(str(value).split())[:TEXT_MAX]
    return f"'{text}" if text.startswith(_FORMULA_START) else text


def typed_row(columns: Sequence[Column], row: tuple) -> list[object]:
    return [safe_cell(value, column.kind) for column, value in zip(columns, row, strict=True)]


def csv_bytes(columns: Sequence[Column], rows: Sequence[list[object]]) -> bytes:
    """UTF-8 with a byte-order mark, so Excel opens Persian text correctly."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([column.header for column in columns])
    writer.writerows(rows)
    return ("﻿" + out.getvalue()).encode("utf-8")


def excel_available() -> bool:
    """Whether Excel files can be built; the package arrived after earlier releases were installed."""
    return importlib.util.find_spec(EXCEL_PACKAGE) is not None


def _new_workbook() -> object:
    # Loaded on use, not at import: a server whose update could not install the package still starts.
    try:
        from openpyxl import Workbook
    except ImportError as exc:
        raise ValueError(EXCEL_UNAVAILABLE) from exc
    return Workbook(write_only=True)


def xlsx_bytes(title: str, columns: Sequence[Column], rows: Sequence[list[object]]) -> bytes:
    """A right-to-left sheet; CPU-bound, so callers run it in a worker thread."""
    book = _new_workbook()
    sheet = book.create_sheet(title=title[:31])
    sheet.sheet_view.rightToLeft = True
    sheet.append([column.header for column in columns])
    for row in rows:
        sheet.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


PERIODS: dict[str, str] = {"7": "۷ روز اخیر", "30": "۳۰ روز اخیر", "m": "این ماه (میلادی)", "pm": "ماه قبل (میلادی)"}


def period_dates(key: str, today: date) -> tuple[str, str]:
    """First and last day (ISO, inclusive) of a quick period for the bot; raises ``ValueError``."""
    if key in ("7", "30"):
        return (today - timedelta(days=int(key) - 1)).isoformat(), today.isoformat()
    first_this_month = today.replace(day=1)
    if key == "m":
        return first_this_month.isoformat(), today.isoformat()
    if key == "pm":
        last_previous = first_this_month - timedelta(days=1)
        return last_previous.replace(day=1).isoformat(), last_previous.isoformat()
    raise ValueError("بازهٔ خروجی نامعتبر است")


def xlsx_book(sheets: Sequence[tuple[str, Sequence[Column], Sequence[list[object]]]]) -> bytes:
    """One right-to-left workbook with a sheet per dataset; CPU-bound, so callers run it in a worker thread."""
    book = _new_workbook()
    for title, columns, rows in sheets:
        sheet = book.create_sheet(title=title[:31])
        sheet.sheet_view.rightToLeft = True
        sheet.append([column.header for column in columns])
        for row in rows:
            sheet.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()
