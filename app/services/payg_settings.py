"""Keys, defaults and choices of the owner's switches for usage-billed representatives (group «مدیریت PAYG»)."""

from __future__ import annotations

PRICE_NOTICE = "billing_price_notice"
WARN_HOURS = "billing_warn_hours"

PAYG_NOTICE_DEFAULTS: dict[str, str] = {PRICE_NOTICE: "1", WARN_HOURS: "24"}

WARN_HOURS_CHOICES: tuple[tuple[str, str], ...] = (
    ("0", "خاموش"), ("12", "۱۲ ساعت مانده"), ("24", "۲۴ ساعت مانده"), ("48", "۲ روز مانده"), ("72", "۳ روز مانده"),
)

WEB_FIELDS: list[tuple] = [
    (
        WARN_HOURS, "هشدار تمام شدن موجودی", "select",
        "از روی مصرف ۲۴ ساعت اخیر؛ ۳ ساعت مانده هم دوباره می‌رود.", list(WARN_HOURS_CHOICES),
    ),
    (PRICE_NOTICE, "خبر تغییر نرخ به نماینده", "toggle", "با تغییر قیمت بسته یا نرخ اختصاصی، نرخ قبلی و جدید می‌رود"),
]
BOT_FIELDS: list[tuple[str, str, str]] = [(key, label, kind) for key, label, kind, *_ in WEB_FIELDS]
