"""The traffic of a user, node or admin as bot text: the totals and the last seven days."""

from __future__ import annotations

from typing import Any

from app.bot.pg_screens import line
from app.services.formatting import format_bytes
from app.services.numbers import to_fa_digits
from app.services.pg_usage_chart import usage_charts

NO_USAGE = "در این بازه مصرفی ثبت نشده است."


def traffic(amount: int) -> str:
    return to_fa_digits(format_bytes(amount))


def usage_lines(answer: Any) -> list[str]:
    charts = usage_charts(answer)
    lines = []
    for days, series in sorted(charts.items()):
        change = series["change_pct"]
        compared = "" if change is None else f" ({'+' if change > 0 else ''}{change}٪ نسبت به دورهٔ قبل)"
        lines.append(line(to_fa_digits(f"{days} روز"), traffic(series["total"]) + to_fa_digits(compared)))
    week = charts[min(charts)]
    lines.append("")
    if not week["has_data"]:
        return [*lines, NO_USAGE]
    return [*lines, *(line(day["weekday"], traffic(day["value"])) for day in week["days"])]
