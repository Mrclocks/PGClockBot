"""Name, price, period, volume and display order of a customer plan, edited one at a time.

The web panel's plan form sets all of them at once; a shop editing its plan in its own bot sets one
per step. Both keep the same rules: a period or volume the shop's PasarGuard role may not grant
to a user is refused, exactly as on the web.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Plan
from app.services.catalog_pricing import MAX_PRICE
from app.services.numbers import normalize_number_text, parse_float, parse_int
from app.services.pg_quota import PgQuotaError, assert_user_plan_within_limits
from app.services.plans_catalog import parse_user_plan_duration_days

GIB = 1024**3
NAME_LIMIT = 128
MAX_PLAN_GB = 1_000_000
MAX_PLAN_DAYS = 36_500
SORT_LIMIT = 1_000_000
INVALID_NUMBER = "یک عدد معتبر بفرستید."


@dataclass(frozen=True, slots=True)
class BasicField:
    label: str
    prompt: str


# Short codes travel in callback data; the order is the order of the plan card's buttons.
BASIC_FIELDS: dict[str, BasicField] = {
    "name": BasicField("✏️ نام", "نام جدید پلن:"),
    "price": BasicField("✏️ قیمت", "قیمت جدید را به تومان بفرستید:"),
    "days": BasicField("✏️ مدت (روز)", "مدت را به روز بفرستید. برای نامحدود <code>0</code> بفرستید:"),
    "gb": BasicField("✏️ حجم (گیگ)", "حجم را به گیگابایت بفرستید. برای نامحدود <code>0</code> بفرستید:"),
    "sort": BasicField("✏️ ترتیب نمایش", "ترتیب نمایش را با عدد بفرستید؛ عدد کوچک‌تر بالاتر نمایش داده می‌شود:"),
}


def _number(parse: Callable[[str], Any], text: str) -> Any:
    try:
        return parse(text)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(INVALID_NUMBER) from None


def _parse_name(text: str) -> str:
    name = text.strip()
    if not name:
        raise ValueError("نام پلن را بفرستید.")
    return name[:NAME_LIMIT]


def _parse_price(text: str) -> int:
    price = _number(parse_int, text)
    if price < 0 or price > MAX_PRICE:
        raise ValueError("قیمت باید بین ۰ و ۲ میلیارد تومان باشد.")
    return int(price)


def _parse_days(text: str) -> int:
    days = _number(parse_user_plan_duration_days, text)
    if days > MAX_PLAN_DAYS:
        raise ValueError("مدت پلن بیش از حد مجاز است.")
    return days


def _parse_gb(text: str) -> float | None:
    if not normalize_number_text(text):
        return None
    gb = _number(parse_float, text)
    if not math.isfinite(gb) or gb < 0 or gb > MAX_PLAN_GB:
        raise ValueError("حجم باید عددی بین ۰ و ۱٬۰۰۰٬۰۰۰ گیگابایت باشد.")
    return None if gb == 0 else gb


def _parse_sort(text: str) -> int:
    order = _number(parse_int, text)
    if abs(order) > SORT_LIMIT:
        raise ValueError(INVALID_NUMBER)
    return int(order)


async def _check_quota(staff: dict[str, Any], session: AsyncSession, *, gb: float | None, days: int) -> None:
    try:
        await assert_user_plan_within_limits(
            staff,
            data_limit=int(gb * GIB) if gb is not None else None,
            duration_days=days,
            label="ویرایش پلن",
            session=session,
        )
    except PgQuotaError as exc:
        raise ValueError(exc.message) from exc


async def set_basic_field(
    session: AsyncSession, plan: Plan, code: str, text: str, *, staff: dict[str, Any]
) -> None:
    """Set one field of ``plan`` from typed text; ``ValueError`` carries the message to show.

    The caller has already checked that ``plan`` belongs to the acting shop.
    """
    if code == "name":
        plan.name = _parse_name(text)
    elif code == "price":
        plan.price = _parse_price(text)
    elif code == "sort":
        plan.sort_order = _parse_sort(text)
    elif code == "days":
        days = _parse_days(text)
        await _check_quota(staff, session, gb=plan.data_limit_gb, days=days)
        plan.duration_days = days
    elif code == "gb":
        gb = _parse_gb(text)
        await _check_quota(staff, session, gb=gb, days=int(plan.duration_days or 0))
        plan.data_limit_gb = gb
    else:
        raise ValueError("این مقدار قابل ویرایش نیست.")
