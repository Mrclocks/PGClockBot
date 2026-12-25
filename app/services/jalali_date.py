"""Jalali (Solar Hijri) calendar conversion and display formatting for Tehran time."""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.services.numbers import to_fa_digits

DISPLAY_ZONE = ZoneInfo("Asia/Tehran")

JALALI_MONTH_NAMES = (
    "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
    "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند",
)
_GREGORIAN_DAYS_BEFORE_MONTH = (0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334)


def gregorian_to_jalali(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    """Convert Gregorian Y/M/D to Jalali Y/M/D (no external deps)."""
    if gy > 1600:
        jy = 979
        gy -= 1600
    else:
        jy = 0
        gy -= 621
    gy2 = gy + 1 if gm > 2 else gy
    days = (
        365 * gy
        + (gy2 + 3) // 4
        - (gy2 + 99) // 100
        + (gy2 + 399) // 400
        - 80
        + gd
        + _GREGORIAN_DAYS_BEFORE_MONTH[gm - 1]
    )
    jy += 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + days // 31
        jd = 1 + (days % 31)
    else:
        jm = 7 + (days - 186) // 30
        jd = 1 + ((days - 186) % 30)
    return int(jy), int(jm), int(jd)


def tehran_time(moment: datetime) -> datetime:
    """``moment`` in Tehran time; naive values are taken as UTC."""
    aware = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return aware.astimezone(DISPLAY_ZONE)


def format_jalali_parts(moment: datetime) -> dict[str, str]:
    """Jalali day, month, month name, year and an unpadded ``1405/9/10`` date, for message variables."""
    local = tehran_time(moment)
    jy, jm, jd = gregorian_to_jalali(local.year, local.month, local.day)
    return {
        "day": str(jd),
        "month": str(jm),
        "month_name": JALALI_MONTH_NAMES[jm - 1],
        "year": str(jy),
        "date": f"{jy}/{jm}/{jd}",
    }


def format_jalali(moment: datetime, *, with_time: bool = False) -> str:
    """``1405/09/10`` (or ``1405/09/10 14:30``) in Tehran time; naive values are taken as UTC."""
    local = tehran_time(moment)
    jy, jm, jd = gregorian_to_jalali(local.year, local.month, local.day)
    date = f"{jy:04d}/{jm:02d}/{jd:02d}"
    return f"{date} {local:%H:%M}" if with_time else date


_WEEKDAY_NAMES = ("دوشنبه", "سه‌شنبه", "چهارشنبه", "پنج‌شنبه", "جمعه", "شنبه", "یکشنبه")


def today_label(now: datetime | None = None) -> str:
    """Today in Tehran as people say it, e.g. «شنبه، ۷ مهر»."""
    local = (now or datetime.now(timezone.utc)).astimezone(DISPLAY_ZONE)
    _, month, day = gregorian_to_jalali(local.year, local.month, local.day)
    return f"{_WEEKDAY_NAMES[local.weekday()]}، {to_fa_digits(day)} {JALALI_MONTH_NAMES[month - 1]}"
