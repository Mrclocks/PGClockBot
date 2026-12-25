"""The calendar every displayed date uses: Jalali by default, Gregorian when the Owner turns the switch on.

The switch is one platform setting. Formatters across the bot, the web panel and the Mini App are synchronous
and have no session, so the value is mirrored here in memory. It is refreshed every time the platform settings
are loaded from the database and every time they are saved, which keeps it at most one settings-cache period
behind the stored row in this single-process app.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone

from app.services.jalali_date import format_jalali, format_jalali_parts, gregorian_to_jalali, tehran_time

SHOW_GREGORIAN_KEY = "show_gregorian_dates"
DATE_DISPLAY_DEFAULTS = {SHOW_GREGORIAN_KEY: "0"}
GROUP_TITLE = "نمایش تاریخ"
WEB_FIELDS: list[tuple[str, str, str, str]] = [
    (
        SHOW_GREGORIAN_KEY,
        "نمایش تاریخ به میلادی",
        "toggle",
        "خاموش: همهٔ تاریخ‌ها شمسی است.",
    ),
]
BOT_FIELDS: list[tuple[str, str, str]] = [(key, label, kind) for key, label, kind, _help in WEB_FIELDS]

GREGORIAN_MONTH_NAMES = (
    "ژانویه", "فوریه", "مارس", "آوریل", "مه", "ژوئن",
    "ژوئیه", "اوت", "سپتامبر", "اکتبر", "نوامبر", "دسامبر",
)
# Unicode calendar ids browser code puts in its Intl.DateTimeFormat locale (fa-IR-u-ca-<id>).
BROWSER_JALALI = "persian"
BROWSER_GREGORIAN = "gregory"

_display = {"gregorian": False}


def is_gregorian_display() -> bool:
    return _display["gregorian"]


def set_gregorian_display(enabled: bool) -> None:
    _display["gregorian"] = bool(enabled)


def apply_date_display_setting(values: Mapping[str, str]) -> None:
    """Follow the saved switch when ``values`` (platform settings) carry it."""
    if SHOW_GREGORIAN_KEY in values:
        set_gregorian_display(str(values[SHOW_GREGORIAN_KEY]).strip() == "1")


def browser_calendar() -> str:
    """The calendar id pages hand to browser code so its dates match the server's."""
    return BROWSER_GREGORIAN if is_gregorian_display() else BROWSER_JALALI


def format_date(moment: datetime, *, with_time: bool = False, with_seconds: bool = False) -> str:
    """``1405/09/10`` or ``2026/12/01`` in Tehran time, with ``HH:MM`` (``:SS``) when asked."""
    if not is_gregorian_display():
        date = format_jalali(moment)
    else:
        date = f"{tehran_time(moment):%Y/%m/%d}"
    if not (with_time or with_seconds):
        return date
    clock = "%H:%M:%S" if with_seconds else "%H:%M"
    return f"{date} {tehran_time(moment).strftime(clock)}"


_NEAR_DAYS = {-1: "دیروز", 0: "امروز", 1: "فردا"}


def format_moment(moment: datetime, *, now: datetime | None = None) -> str:
    """``امروز 14:30``, ``دیروز 09:15`` or ``فردا 10:00`` in Tehran time; any other day is its date alone."""
    local = tehran_time(moment)
    today = tehran_time(now or datetime.now(timezone.utc)).date()
    near = _NEAR_DAYS.get((local.date() - today) // timedelta(days=1))
    return f"{near} {local:%H:%M}" if near else format_date(moment)


def format_month(moment: datetime) -> str:
    """``1405/09`` or ``2026/12``: a monthly period's label."""
    local = tehran_time(moment)
    if is_gregorian_display():
        return f"{local:%Y/%m}"
    jy, jm, _jd = gregorian_to_jalali(local.year, local.month, local.day)
    return f"{jy:04d}/{jm:02d}"


def date_parts(moment: datetime) -> dict[str, str]:
    """Day, month, month name, year and an unpadded date in the displayed calendar, for message variables."""
    if not is_gregorian_display():
        return format_jalali_parts(moment)
    local = tehran_time(moment)
    return {
        "day": str(local.day),
        "month": str(local.month),
        "month_name": GREGORIAN_MONTH_NAMES[local.month - 1],
        "year": str(local.year),
        "date": f"{local.year}/{local.month}/{local.day}",
    }


def format_long_date(moment: datetime) -> str:
    """``10 آذر 1405`` or ``1 دسامبر 2026``."""
    parts = date_parts(moment)
    return f"{parts['day']} {parts['month_name']} {parts['year']}"
