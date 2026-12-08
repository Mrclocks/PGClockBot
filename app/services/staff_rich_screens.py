"""The finance report and the dashboards of the admin and shop panels as Telegram rich messages.

Each builder takes the same data as the text screen it stands in for, so both always show the
same numbers; the text screen stays the fallback for a client that refuses the rich message.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from aiogram.types import InputRichMessage, RichTextUrl

from app.services.finance_reports import PERIOD_LABELS_FA
from app.services.formatting import format_number, format_toman
from app.services.numbers import to_fa_digits
from app.services.rich_report import RichGrid, RichSection, build_rich_report

PAYMENT_METHOD_LIMIT = 5
FINANCE_WEB_HINT = "جزئیات بیشتر: "
FINANCE_WEB_LINK = "پنل وب"
FINANCE_WEB_PATH = "/finance?tab=reports"
ADMIN_DASHBOARD_TITLE = "📊 داشبورد"
SHOP_DASHBOARD_TITLE = "🏠 خانه نماینده"


def finance_report_rich(report: Mapping[str, Any], *, currency: str, panel_url: str = "") -> InputRichMessage:
    """``format_finance_report_telegram`` as sections, with the period comparison as one grid.

    ``panel_url`` is the web panel's base; the footer links to the full report there when it is set.
    """
    period = str(report.get("period") or "week")
    label = str(report.get("period_label") or PERIOD_LABELS_FA.get(period, ""))
    active = report.get("active") or {}
    ops = report.get("ops") or {}
    sections = [
        RichSection(text=to_fa_digits(f"🕒 {report.get('generated_at') or ''}".strip())),
        RichSection(heading="💰 فروش", rows=[
            ("درآمد", _money(active.get("revenue"), currency)),
            ("فروش موفق", _count(active.get("delivered"))),
            ("سفارش ثبت‌شده", _count(active.get("orders"))),
            ("میانگین فروش", _money(active.get("avg_order"), currency)),
        ]),
        RichSection(heading="👥 کاربران", rows=[
            ("کل کاربران", _count(ops.get("total_users"))),
            ("کاربران جدید", _count(active.get("new_users"))),
            ("مسدود", _count(ops.get("blocked_users"))),
            ("بدون سرویس", _count(ops.get("no_service_users"))),
        ]),
        RichSection(heading="🛠 عملیات", rows=[
            ("رسید معلق", _count(ops.get("pending_receipts"))),
            ("تیکت باز", _count(ops.get("open_tickets"))),
            ("تحویل ناموفق", _count(ops.get("delivery_failures"))),
            ("نزدیک انقضا", _count(ops.get("expiring_services"))),
            ("حجم کم", _count(ops.get("low_volume_services"))),
        ]),
        RichSection(heading="💳 روش پرداخت (فروش موفق)", grid=_methods_grid(report.get("payment_methods"), currency)),
        RichSection(heading="📈 مقایسهٔ دوره‌ها", grid=_periods_grid(report.get("periods") or {}, currency)),
    ]
    return build_rich_report(f"📊 گزارش مالی — {label}", sections, footer=_finance_footer(panel_url))


def admin_dashboard_rich(summary: Mapping[str, Any], *, version: str) -> InputRichMessage:
    rows = [
        ("👥 کاربران", _count(summary.get("users"))),
        ("🛒 سفارش‌ها", _count(summary.get("orders"))),
        ("⏳ در انتظار تأیید", _count(summary.get("pending_orders"))),
        ("🧾 رسید در انتظار بررسی", _count(summary.get("pending"))),
        ("📦 سرویس‌ها", _count(summary.get("services"))),
    ]
    return build_rich_report(ADMIN_DASHBOARD_TITLE, [RichSection(rows=rows)], footer=f"🔢 نسخه v{version}")


def shop_dashboard_rich(summary: Mapping[str, Any]) -> InputRichMessage:
    rows = [
        ("👥 مشتریان", _count(summary.get("users"))),
        ("🛒 سفارش‌ها", _count(summary.get("orders"))),
        ("🧾 رسید در انتظار", _count(summary.get("pending"))),
        ("🎫 تیکت باز", _count(summary.get("tickets"))),
    ]
    return build_rich_report(SHOP_DASHBOARD_TITLE, [RichSection(rows=rows)])


def _methods_grid(methods: Any, currency: str) -> RichGrid:
    rows = [
        [
            str(m.get("label") or m.get("method") or "—"),
            _count(m.get("count")),
            _money(m.get("amount"), currency),
            f"{_count(m.get('share_pct'))}٪",
        ]
        for m in list(methods or [])[:PAYMENT_METHOD_LIMIT]
    ]
    return RichGrid(header=["روش", "تعداد", "مبلغ", "سهم"], rows=rows)


def _finance_footer(panel_url: str) -> list[Any] | None:
    base = (panel_url or "").strip().rstrip("/")
    if not base.startswith(("https://", "http://")):
        return None
    return [FINANCE_WEB_HINT, RichTextUrl(text=FINANCE_WEB_LINK, url=f"{base}{FINANCE_WEB_PATH}")]


def _periods_grid(periods: Mapping[str, Any], currency: str) -> RichGrid:
    """Four columns on a phone: the currency sits in the row label so a cell holds only the amount."""
    keys = list(PERIOD_LABELS_FA)
    buckets = [periods.get(key) or {} for key in keys]
    return RichGrid(
        header=["", *(PERIOD_LABELS_FA[key] for key in keys)],
        rows=[
            [f"درآمد ({currency})", *(_amount(b.get("revenue")) for b in buckets)],
            ["فروش", *(_count(b.get("delivered")) for b in buckets)],
            ["سفارش", *(_count(b.get("orders")) for b in buckets)],
            ["کاربر جدید", *(_count(b.get("new_users")) for b in buckets)],
        ],
    )


def _count(value: Any) -> str:
    try:
        return str(int(value or 0))
    except (TypeError, ValueError):
        return "0"


def _amount(value: Any) -> str:
    try:
        return format_number(int(value or 0))
    except (TypeError, ValueError):
        return format_number(0)


def _money(value: Any, currency: str) -> str:
    try:
        amount = int(value or 0)
    except (TypeError, ValueError):
        amount = 0
    return format_toman(amount, currency)
