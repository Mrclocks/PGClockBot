"""The customer's order card as a rich table: number, kind, plan, amount, status and time, then the next step."""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from aiogram.types import InputRichMessage

from app.services.customer_orders import CustomerOrder
from app.services.jalali_date import gregorian_to_jalali
from app.services.formatting import format_toman
from app.services.rich_report import RichSection, Verbatim, build_rich_report

DISPLAY_ZONE = ZoneInfo("Asia/Tehran")


def jalali_time(value: datetime) -> str:
    local = (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(DISPLAY_ZONE)
    jy, jm, jd = gregorian_to_jalali(local.year, local.month, local.day)
    return f"{jy:04d}/{jm:02d}/{jd:02d} {local:%H:%M}"


def order_card_rich(item: CustomerOrder, *, currency: str, hint: str | None) -> InputRichMessage:
    """Rich values are plain text (never parsed as markup), so a plan name cannot become formatting."""
    rows: list[tuple[str, str | Verbatim]] = [
        ("نوع", item.kind),
        *([("سرویس", Verbatim(item.service_name, ltr=True))] if item.service_name else []),
        ("پلن", Verbatim(item.plan_name) if item.plan_name else "—"),
        ("مبلغ", format_toman(item.amount, currency)),
        ("وضعیت", item.status_text),
    ]
    if item.created_at:
        rows.append(("ثبت", jalali_time(item.created_at)))
    sections = [RichSection(rows=rows)]
    if hint:
        sections.append(RichSection(text=hint))
    return build_rich_report(f"🧾 سفارش #{item.order_id}", sections)
