"""Settings of customer outage reports, per shop (``None`` is the platform bot).

The shop decides whether its customers may report, which operators and provinces they choose
from, how long a report counts, how many customers make an alert, and whether reporters hear
when the problem is fixed. Reading never fails: a missing or broken value falls back to its
default, so an old database or a hand-edited row cannot break the support menu.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from app.services.outage_catalog import DEFAULT_OPERATOR_KEYS, OPERATORS, PROVINCES, OutageChoice, pick

ENABLED_KEY = "outage_enabled"
OPERATORS_KEY = "outage_operators"
PROVINCES_KEY = "outage_provinces"
WINDOW_KEY = "outage_window_minutes"
THRESHOLD_KEY = "outage_alert_threshold"
NOTIFY_REPORTERS_KEY = "outage_notify_reporters"

ALL_PROVINCES = "all"
# The customer notice queued for each reporter when staff mark the config fixed.
RESOLVED_ACTION = "outage_resolved"
RESOLVED_TEXT = (
    "✅ <b>مشکل اتصال برطرف شد</b>\nکانفیگ: <code>{name}</code>\n"
    "قطعی‌ای که گزارش داده بودید رفع شده است. اگر هنوز وصل نمی‌شوید، یک بار اتصال را قطع و وصل کنید "
    "یا اشتراک را در برنامه به‌روزرسانی کنید."
)
OUTAGE_DEFAULTS: dict[str, str] = {
    ENABLED_KEY: "0",
    OPERATORS_KEY: ",".join(DEFAULT_OPERATOR_KEYS),
    PROVINCES_KEY: ALL_PROVINCES,
    WINDOW_KEY: "60",
    THRESHOLD_KEY: "20",
    NOTIFY_REPORTERS_KEY: "1",
}
OUTAGE_BOUNDS: dict[str, tuple[int, int]] = {WINDOW_KEY: (10, 1440), THRESHOLD_KEY: (0, 100_000)}
_ON = {"1", "true", "on", "yes"}


class OutageSettingsError(ValueError):
    """A submitted setting the staff member must fix (Persian, safe to show)."""


@dataclass(frozen=True, slots=True)
class OutagePolicy:
    enabled: bool
    operators: tuple[OutageChoice, ...]
    provinces: tuple[OutageChoice, ...]
    all_provinces: bool
    window: timedelta
    alert_threshold: int
    notify_reporters: bool

    @property
    def window_minutes(self) -> int:
        return int(self.window.total_seconds() // 60)

    @property
    def alerts_on(self) -> bool:
        return self.alert_threshold > 0


def _bounded(ui: Mapping[str, Any], key: str) -> int:
    low, high = OUTAGE_BOUNDS[key]
    raw = str(ui.get(key, OUTAGE_DEFAULTS[key])).strip()
    value = int(raw) if raw.isdigit() else int(OUTAGE_DEFAULTS[key])
    return min(max(value, low), high)


def _keys(raw: Any) -> list[str]:
    return [part for part in str(raw or "").replace(" ", "").split(",") if part]


def outage_policy(ui: Mapping[str, Any]) -> OutagePolicy:
    operators = pick(OPERATORS, _keys(ui.get(OPERATORS_KEY, OUTAGE_DEFAULTS[OPERATORS_KEY])))
    raw_provinces = str(ui.get(PROVINCES_KEY, OUTAGE_DEFAULTS[PROVINCES_KEY]) or "").strip().lower()
    all_provinces = raw_provinces in {"", ALL_PROVINCES}
    provinces = PROVINCES if all_provinces else pick(PROVINCES, _keys(raw_provinces))
    return OutagePolicy(
        enabled=str(ui.get(ENABLED_KEY, OUTAGE_DEFAULTS[ENABLED_KEY])).strip().lower() in _ON,
        operators=operators or pick(OPERATORS, DEFAULT_OPERATOR_KEYS),
        provinces=provinces or PROVINCES,
        all_provinces=all_provinces or not provinces,
        window=timedelta(minutes=_bounded(ui, WINDOW_KEY)),
        alert_threshold=_bounded(ui, THRESHOLD_KEY),
        notify_reporters=str(ui.get(NOTIFY_REPORTERS_KEY, OUTAGE_DEFAULTS[NOTIFY_REPORTERS_KEY])).strip().lower() in _ON,
    )


def _number(form: Mapping[str, Any], key: str, label: str) -> str:
    raw = str(form.get(key) or "").strip()
    low, high = OUTAGE_BOUNDS[key]
    if not raw.isdigit() or not low <= int(raw) <= high:
        raise OutageSettingsError(f"{label} باید عددی بین {low} و {high} باشد.")
    return str(int(raw))


@dataclass(frozen=True, slots=True)
class OutageForm:
    """What the settings form submitted: single values and the ticked operator and province keys."""

    values: Mapping[str, Any]
    operators: tuple[str, ...]
    provinces: tuple[str, ...]


def settings_from_form(form: OutageForm) -> dict[str, str]:
    """The setting values to store; ``OutageSettingsError`` names the field to fix."""
    operators = pick(OPERATORS, form.operators)
    if not operators:
        raise OutageSettingsError("دست‌کم یک اپراتور را انتخاب کنید.")
    all_provinces = str(form.values.get("provinces_mode") or "").strip().lower() == ALL_PROVINCES
    provinces = pick(PROVINCES, form.provinces)
    if not all_provinces and not provinces:
        raise OutageSettingsError("دست‌کم یک استان را انتخاب کنید، یا «همهٔ استان‌ها» را بزنید.")
    return {
        ENABLED_KEY: "1" if str(form.values.get(ENABLED_KEY) or "").strip().lower() in _ON else "0",
        NOTIFY_REPORTERS_KEY: "1" if str(form.values.get(NOTIFY_REPORTERS_KEY) or "").strip().lower() in _ON else "0",
        OPERATORS_KEY: ",".join(choice.key for choice in operators),
        PROVINCES_KEY: ALL_PROVINCES if all_provinces else ",".join(choice.key for choice in provinces),
        WINDOW_KEY: _number(form.values, WINDOW_KEY, "بازهٔ شمارش"),
        THRESHOLD_KEY: _number(form.values, THRESHOLD_KEY, "آستانهٔ هشدار"),
    }
