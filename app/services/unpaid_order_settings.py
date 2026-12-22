"""Settings of the unpaid-purchase reminder (``unpaid_order_reminder``); ``users`` reads them to build the settings."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

HOURS_KEY = "unpaid_order_reminder_hours"
WEEKLY_MAX_KEY = "unpaid_order_reminder_weekly_max"
REMINDER_DEFAULTS: dict[str, str] = {HOURS_KEY: "0", WEEKLY_MAX_KEY: "2"}
REMINDER_BOUNDS: dict[str, tuple[int, int]] = {HOURS_KEY: (0, 72), WEEKLY_MAX_KEY: (1, 7)}
WEB_FIELDS: list[tuple[str, str, str, str]] = [
    (
        HOURS_KEY, "یادآوری خرید پرداخت‌نشده (ساعت)", "number",
        "اگر مشتری سفارشی ثبت کند و این‌قدر ساعت پرداخت نکند، یک بار پیامی با دکمهٔ ادامهٔ پرداخت می‌گیرد. "
        "برای هر سفارش فقط یک پیام. ۰ = خاموش. حداکثر ۷۲.",
    ),
    (
        WEEKLY_MAX_KEY, "سقف یادآوری هر مشتری در هفته", "number",
        "مشتری‌ای که چند خرید را نیمه‌کاره رها کند، در هفت روز بیش از این تعداد پیام یادآوری نمی‌گیرد. از ۱ تا ۷.",
    ),
]
BOT_FIELDS: list[tuple[str, str, str]] = [(key, label, kind) for key, label, kind, _help in WEB_FIELDS]


def reminder_number(ui: Mapping[str, Any], key: str) -> int:
    """The saved number inside its bounds; the default when it is not a number."""
    low, high = REMINDER_BOUNDS[key]
    try:
        value = int(str(ui.get(key, REMINDER_DEFAULTS[key])).strip())
    except ValueError:
        value = int(REMINDER_DEFAULTS[key])
    return min(max(value, low), high)
