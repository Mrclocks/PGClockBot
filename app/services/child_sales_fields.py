"""Keys, defaults and choices of a representative's settings for selling sub-representation; free of database imports."""

from __future__ import annotations

from dataclasses import dataclass

from app.services.representative_plan_fields import END_WARN_CHOICES

SELL_KEY = "child_sales_on"
AUTO_KEY = "child_sales_auto"
WARN_KEY = "child_end_warn_days"
CHILD_SALES_DEFAULTS: dict[str, str] = {SELL_KEY: "0", AUTO_KEY: "0", WARN_KEY: "3"}


@dataclass(frozen=True, slots=True)
class SalesField:
    key: str
    label: str
    note: str
    choices: tuple[tuple[str, str], ...]


SALES_FIELDS: tuple[SalesField, ...] = (
    SalesField(
        SELL_KEY, "فروش در ربات", "پلن‌های روشن در ربات شما نمایش داده می‌شود.", (("0", "خاموش"), ("1", "روشن")),
    ),
    SalesField(
        AUTO_KEY, "تأیید درخواست", "خودکار فقط بعد از پرداخت قطعی انجام می‌شود.", (("0", "دستی"), ("1", "خودکار")),
    ),
    SalesField(WARN_KEY, "یادآوری پایان", "پیش از پایان زمان به زیرمجموعه گفته می‌شود.", END_WARN_CHOICES),
)
