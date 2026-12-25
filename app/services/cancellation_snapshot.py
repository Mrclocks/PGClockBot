"""How a service was used, recorded when its cancellation is requested, for the staff who decide on it.

The request already reads the panel user to quote the refund. The same answer gives the last connection,
the last subscription update, the client that fetched the subscription, and the traffic used; they are
saved on the request because the panel user is gone once the cancellation is approved. The number of
refunds the customer already received in the same shop is counted at the same moment. When the panel did
not answer, the request is still recorded and the staff message says the connection is unknown.
"""
from __future__ import annotations

import html
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ServiceCancellation
from app.services.date_display import date_parts
from app.services.formatting import format_bytes, format_bytes_ratio, kv_line
from app.services.numbers import to_fa_digits
from app.services.panel_values import byte_count, panel_time

# Matches the ``sub_client`` column length.
CLIENT_MAX_LENGTH = 255
PRIOR_REFUND_WINDOW_DAYS = 90
NEVER_LABEL = "هرگز"
UNKNOWN_LABEL = "نامشخص"
UNLIMITED_LABEL = "نامحدود"
_DISPLAY_ZONE = ZoneInfo("Asia/Tehran")


@dataclass(frozen=True, slots=True)
class ConnectionSnapshot:
    """The panel facts saved on a cancellation request; None fields were absent in the panel answer."""

    last_online_at: datetime | None
    sub_updated_at: datetime | None
    sub_client: str | None
    used_bytes: int | None
    data_limit_bytes: int | None


def clean_client(value: Any) -> str | None:
    """The subscription client name as one printable line, cut to the column length."""
    if not isinstance(value, str):
        return None
    printable = "".join(" " if unicodedata.category(ch)[0] == "C" else ch for ch in value)
    text = " ".join(printable.split())
    return text[:CLIENT_MAX_LENGTH] or None


def snapshot_from_info(info: Mapping[str, Any]) -> ConnectionSnapshot:
    return ConnectionSnapshot(
        last_online_at=panel_time(info.get("online_at")),
        sub_updated_at=panel_time(info.get("sub_updated_at")),
        sub_client=clean_client(info.get("sub_last_user_agent")),
        used_bytes=byte_count(info.get("used_traffic")),
        data_limit_bytes=byte_count(info.get("data_limit")),
    )


async def prior_refund_count(session: AsyncSession, *, user_id: int, shop_id: int | None, now: datetime) -> int:
    """Approved cancellations of this customer in this shop over the last ``PRIOR_REFUND_WINDOW_DAYS`` days."""
    shop = ServiceCancellation.reseller_id.is_(None) if shop_id is None else ServiceCancellation.reseller_id == shop_id
    count = await session.scalar(select(func.count(ServiceCancellation.id)).where(
        ServiceCancellation.user_id == user_id,
        shop,
        ServiceCancellation.status == "approved",
        ServiceCancellation.created_at >= now - timedelta(days=PRIOR_REFUND_WINDOW_DAYS),
    ))
    return int(count or 0)


def elapsed_label(moment: datetime, now: datetime) -> str:
    """«۲ ساعت پیش», for a time in the past."""
    elapsed = max(timedelta(0), now - moment)
    if elapsed < timedelta(minutes=1):
        return "همین حالا"
    if elapsed < timedelta(hours=1):
        return f"{to_fa_digits(int(elapsed.total_seconds() // 60))} دقیقه پیش"
    if elapsed < timedelta(days=1):
        return f"{to_fa_digits(int(elapsed.total_seconds() // 3600))} ساعت پیش"
    return f"{to_fa_digits(elapsed.days)} روز پیش"


def moment_label(moment: datetime | None, now: datetime) -> str:
    """«۱۴۰۵/۹/۱۰ ۱۴:۲۰ (۲ روز پیش)» in Tehran time, or «هرگز» when the panel had no time."""
    if moment is None:
        return NEVER_LABEL
    local = moment.astimezone(_DISPLAY_ZONE)
    stamp = to_fa_digits(f"{date_parts(local)['date']} {local.strftime('%H:%M')}")
    return f"{stamp} ({elapsed_label(moment, now)})"


def usage_label(used_bytes: int | None, data_limit_bytes: int | None) -> str:
    """«۱۲ از ۵۰ گیگ (۲۴٪)»; a zero or missing limit is unlimited volume."""
    if used_bytes is None:
        return UNKNOWN_LABEL
    if not data_limit_bytes:
        return to_fa_digits(f"{format_bytes(used_bytes)} از {UNLIMITED_LABEL}")
    percent = min(100, used_bytes * 100 // data_limit_bytes)
    return to_fa_digits(f"{format_bytes_ratio(used_bytes, data_limit_bytes, joiner=' از ')} ({percent}٪)")


@dataclass(frozen=True, slots=True)
class ConnectionFact:
    """One plain-text row of the snapshot; ``verbatim`` marks customer-supplied text shown as code."""

    emoji: str
    label: str
    value: str
    verbatim: bool = False


def connection_facts(row: ServiceCancellation, *, now: datetime) -> list[ConnectionFact]:
    """Rows for staff, unescaped; empty for a request recorded before the snapshot existed."""
    if row.connection_read_at is None and row.prior_refunds is None:
        return []
    if row.connection_read_at is None:
        facts = [ConnectionFact("🔌", "وضعیت اتصال", "پنل هنگام ثبت درخواست پاسخ نداد")]
    else:
        facts = [
            ConnectionFact("🔌", "آخرین اتصال", moment_label(row.last_online_at, now)),
            ConnectionFact("🔄", "آخرین آپدیت لینک ساب", moment_label(row.sub_updated_at, now)),
            ConnectionFact("📱", "کلاینت متصل", row.sub_client or UNKNOWN_LABEL, verbatim=bool(row.sub_client)),
            ConnectionFact("📈", "مصرف", usage_label(row.used_bytes, row.data_limit_bytes)),
        ]
    if row.prior_refunds:
        count, window = to_fa_digits(row.prior_refunds), to_fa_digits(PRIOR_REFUND_WINDOW_DAYS)
        facts.append(ConnectionFact("⚠️", "لغو قبلی", f"{count} بار در {window} روز اخیر"))
    return facts


def facts_by_request(rows: Iterable[ServiceCancellation]) -> dict[int, list[ConnectionFact]]:
    """Snapshot rows of each request for a list page, keyed by request id."""
    now = datetime.now(timezone.utc)
    return {int(row.id): connection_facts(row, now=now) for row in rows}


def connection_lines(row: ServiceCancellation, *, now: datetime) -> list[str]:
    """The snapshot as Telegram HTML rows; customer text is escaped."""
    lines = []
    for fact in connection_facts(row, now=now):
        value = html.escape(fact.value)
        lines.append(kv_line(fact.emoji, fact.label, f"<code>{value}</code>" if fact.verbatim else value))
    return lines
