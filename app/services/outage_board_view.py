"""The outage board as a Telegram screen: every incident staff may still mark fixed, with its count.

The web page (``/outage-reports``) shows the same board. Here it lists the open incidents, also
those under the alert threshold, and the quiet ones (no report within the window) that nobody has
marked fixed yet, since their customers still wait for the «fixed» message. Names are escaped for
Telegram HTML; the rich layout keeps them as plain text.
"""

from __future__ import annotations

import html
from dataclasses import dataclass

from aiogram.types import InputRichMessage

from app.services.date_display import format_date
from app.services.numbers import to_fa_digits
from app.services.outage_reports import ALERT_NONE, STATUS_EXPIRED, BoardRow, IncidentBoard
from app.services.rich_report import RichGrid, RichSection, build_rich_report

BOARD_TITLE = "🚨 <b>گزارش‌های قطعی</b>"
RICH_BOARD_TITLE = "🚨 گزارش‌های قطعی"
BOARD_HINT = "برای جزئیات و «رفع شد» روی کانفیگ بزنید."
RICH_BOARD_HEADER = ["کانفیگ", "مشتری", "آخرین گزارش", "وضعیت"]
STATE_OPEN = "باز"
STATE_QUIET = "گزارش تازه‌ای نیامد"
STATE_UNDER_THRESHOLD = "زیر آستانه"
EMPTY = "گزارش قطعی بازی نیست."
FEATURE_OFF_NOTE = "ℹ️ ثبت گزارش قطعی برای مشتریان خاموش است؛ از وب‌پنل روشن می‌شود."
OPEN_MARK = "🔴"
QUIET_MARK = "⏸"
BUTTON_NAME_LIMIT = 40


@dataclass(frozen=True, slots=True)
class BoardEntry:
    """One incident on the Telegram board and the label of its button."""

    incident_id: int
    button_text: str


def unresolved_rows(board: IncidentBoard) -> list[BoardRow]:
    """Open incidents first, then quiet ones not yet marked fixed; resolved ones are left out."""
    quiet = [row for row in board.closed if row.incident.status == STATUS_EXPIRED]
    return [*board.active, *quiet]


def _mark(row: BoardRow) -> str:
    return QUIET_MARK if row.is_quiet or row.incident.status == STATUS_EXPIRED else OPEN_MARK


def _host(row: BoardRow) -> str:
    return row.incident.host_name or str(row.incident.pg_host_id)


def _row_line(row: BoardRow, *, threshold: int) -> str:
    customers = to_fa_digits(row.stats.customers)
    when = to_fa_digits(format_date(row.incident.last_report_at, with_time=True))
    line = f"{_mark(row)} <code>{html.escape(_host(row))}</code> — {customers} مشتری\n    آخرین گزارش: {when}"
    if row.incident.status == STATUS_EXPIRED:
        line += " · گزارش تازه‌ای نیامد"
    elif row.incident.alert_status == ALERT_NONE and threshold > 0:
        line += f" · زیر آستانهٔ اعلان ({to_fa_digits(threshold)})"
    return line


def board_text(board: IncidentBoard) -> str:
    rows = unresolved_rows(board)
    policy = board.policy
    lines = [BOARD_TITLE, _policy_line(board), ""]
    lines.extend(_row_line(row, threshold=policy.alert_threshold) for row in rows)
    if not rows:
        lines.append(EMPTY)
    else:
        lines.append(f"\n{BOARD_HINT}")
    if not policy.enabled:
        lines.append(f"\n{FEATURE_OFF_NOTE}")
    return "\n".join(lines)


def _policy_line(board: IncidentBoard) -> str:
    policy = board.policy
    return (
        f"آستانهٔ اعلان: {to_fa_digits(policy.alert_threshold)} مشتری · "
        f"بازهٔ شمارش: {to_fa_digits(policy.window_minutes)} دقیقه"
    )


def board_rich(board: IncidentBoard) -> InputRichMessage:
    """The same board as one table; config names are plain text, never markup."""
    rows = unresolved_rows(board)
    threshold = board.policy.alert_threshold
    grid = RichGrid(
        header=RICH_BOARD_HEADER,
        rows=[
            [
                f"{_mark(row)} {_host(row)}",
                str(row.stats.customers),
                format_date(row.incident.last_report_at, with_time=True),
                _row_state(row, threshold=threshold),
            ]
            for row in rows
        ],
        text_columns=frozenset({0, 3}),
    )
    notes = [BOARD_HINT if rows else EMPTY]
    if not board.policy.enabled:
        notes.append(FEATURE_OFF_NOTE)
    sections = [RichSection(text=_policy_line(board), grid=grid), RichSection(lines=notes)]
    return build_rich_report(RICH_BOARD_TITLE, sections)


def _row_state(row: BoardRow, *, threshold: int) -> str:
    if row.incident.status == STATUS_EXPIRED:
        return STATE_QUIET
    if row.incident.alert_status == ALERT_NONE and threshold > 0:
        return STATE_UNDER_THRESHOLD
    return STATE_OPEN


def board_entries(board: IncidentBoard) -> list[BoardEntry]:
    """A button per incident: its mark, config name (cut to fit) and customer count."""
    return [
        BoardEntry(
            int(row.incident.id),
            f"{_mark(row)} {_host(row)[:BUTTON_NAME_LIMIT]} ({to_fa_digits(row.stats.customers)})",
        )
        for row in unresolved_rows(board)
    ]
