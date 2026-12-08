"""The outage board as a Telegram screen: every incident staff may still mark fixed, with its count.

The web page (``/outage-reports``) shows the same board. Here it lists the open incidents, also
those under the alert threshold, and the quiet ones (no report within the window) that nobody has
marked fixed yet, since their customers still wait for the «fixed» message. Names are escaped for
Telegram HTML.
"""

from __future__ import annotations

import html
from dataclasses import dataclass

from app.services.date_display import format_date
from app.services.numbers import to_fa_digits
from app.services.outage_reports import ALERT_NONE, STATUS_EXPIRED, BoardRow, IncidentBoard

BOARD_TITLE = "🚨 <b>گزارش‌های قطعی</b>"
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
    lines = [
        BOARD_TITLE,
        f"آستانهٔ اعلان: {to_fa_digits(policy.alert_threshold)} مشتری · "
        f"بازهٔ شمارش: {to_fa_digits(policy.window_minutes)} دقیقه",
        "",
    ]
    lines.extend(_row_line(row, threshold=policy.alert_threshold) for row in rows)
    if not rows:
        lines.append(EMPTY)
    else:
        lines.append("\nبرای جزئیات و «رفع شد» روی کانفیگ بزنید.")
    if not policy.enabled:
        lines.append(f"\n{FEATURE_OFF_NOTE}")
    return "\n".join(lines)


def board_entries(board: IncidentBoard) -> list[BoardEntry]:
    """A button per incident: its mark, config name (cut to fit) and customer count."""
    return [
        BoardEntry(
            int(row.incident.id),
            f"{_mark(row)} {_host(row)[:BUTTON_NAME_LIMIT]} ({to_fa_digits(row.stats.customers)})",
        )
        for row in unresolved_rows(board)
    ]
