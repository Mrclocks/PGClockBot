"""The customer's «📜 تراکنش‌ها» screen: the text list and the rich table, built from the same rows.

Both bot entry points (the wallet button and the reply keyboard) show this screen, so it is
built once here. A reason can carry a plan or service name, so the text list escapes it; the
rich table holds plain text that Telegram does not parse.
"""

from __future__ import annotations

import html
from collections.abc import Sequence
from datetime import timezone
from zoneinfo import ZoneInfo

from aiogram.types import InputRichMessage

from app.services.formatting import format_message, format_toman
from app.services.rich_report import RichGrid, RichSection, build_rich_report
from app.services.wallet import ActivityLine

TITLE = "📜 تراکنش‌ها"
EMPTY_TEXT = "تراکنشی ثبت نشده."
ACTIVITY_LIMIT = 15
_TEHRAN = ZoneInfo("Asia/Tehran")
_DATE_FORMAT = "%Y/%m/%d %H:%M"
_NO_DATE = "—"
# The reason is written text (plan and service names); the date and amount are values.
_REASON_COLUMN = 2


def activity_text(lines: Sequence[ActivityLine], *, currency: str) -> str:
    """The text screen: one «amount — reason» line per row, newest first."""
    if not lines:
        return format_message(TITLE, EMPTY_TEXT)
    body = "\n".join(f"{_signed(line.amount, currency)} — {html.escape(line.reason)}" for line in lines)
    return format_message(TITLE, body)


def activity_rich(lines: Sequence[ActivityLine], *, currency: str) -> InputRichMessage | None:
    """The same rows as a date / amount / reason table; None when there is nothing to show."""
    if not lines:
        return None
    rows = [[_when(line), _signed(line.amount, currency), line.reason] for line in lines]
    grid = RichGrid(header=["تاریخ", "مبلغ", "شرح"], rows=rows, text_columns=frozenset({_REASON_COLUMN}))
    return build_rich_report(TITLE, [RichSection(grid=grid)])


def _signed(amount: int, currency: str) -> str:
    return f"{'+' if amount >= 0 else ''}{format_toman(amount, currency)}"


def _when(line: ActivityLine) -> str:
    created = line.created_at
    if created is None:
        return _NO_DATE
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return created.astimezone(_TEHRAN).strftime(_DATE_FORMAT)
