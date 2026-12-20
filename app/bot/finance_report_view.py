"""The period tabs of the finance report («روز / هفته / ماه»), for the admin's and a shop's report."""

from __future__ import annotations

from app.bot.view_switch import ViewOption
from app.services.finance_reports import PERIOD_LABELS_FA

DEFAULT_PERIOD = "week"


def report_period(data: str | None) -> str:
    """The period a report callback asks for (``<base>:<period>``); anything else is the week."""
    period = (data or "").rsplit(":", 1)[-1]
    return period if period in PERIOD_LABELS_FA else DEFAULT_PERIOD


def period_options(base: str, current: str) -> list[ViewOption]:
    return [
        ViewOption(label=label, callback_data=f"{base}:{key}", active=key == current)
        for key, label in PERIOD_LABELS_FA.items()
    ]
