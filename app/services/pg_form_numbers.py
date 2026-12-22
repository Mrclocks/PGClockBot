"""The text, numbers, volumes and reset periods the PasarGuard forms take and show."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.services.numbers import parse_float, parse_int

BYTES_PER_GB = 1024**3
MAX_BYTES = 2**63 - 1
RESET_STRATEGY_MSG = "دورهٔ ریست نامعتبر است"
NO_RESET = "no_reset"
MAX_PORT = 65535
PORT_MSG = "پورت باید بین ۱ تا ۶۵۵۳۵ باشد"
GROUP_REQUIRED_MSG = "حداقل یک گروه انتخاب کنید"

# PasarGuard's reset periods with the words the panel shows for them.
RESET_STRATEGIES = {
    NO_RESET: "بدون ریست",
    "day": "روزانه",
    "week": "هفتگی",
    "month": "ماهانه",
    "year": "سالانه",
}


def form_text(form: Mapping[str, Any], key: str) -> str:
    return str(form.get(key) or "").strip()


def bounded_int(text: str, *, low: int, high: int, message: str) -> int:
    try:
        value = parse_int(text)
    except (ValueError, OverflowError):
        raise ValueError(message) from None
    if not low <= value <= high:
        raise ValueError(message)
    return value


def number_text(value: Any) -> str:
    """A form value with at most two decimals and no trailing zeros."""
    return f"{float(value or 0):.2f}".rstrip("0").rstrip(".") or "0"


def gigabytes_to_bytes(text: str, *, message: str) -> int:
    """Typed gigabytes in bytes; raises ``ValueError(message)`` for anything out of range, NaN included."""
    try:
        gigabytes = parse_float(text)
    except ValueError:
        raise ValueError(message) from None
    if not 0 <= gigabytes * BYTES_PER_GB <= MAX_BYTES:
        raise ValueError(message)
    return int(gigabytes * BYTES_PER_GB)


def reset_strategy(text: str) -> str:
    if text not in RESET_STRATEGIES:
        raise ValueError(RESET_STRATEGY_MSG)
    return text
