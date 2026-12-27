"""Names of the «پلن مصرفی» setting groups, and the keys, defaults and choices of its warnings and usage cap."""

from __future__ import annotations

MAIN_GROUP = "پلن مصرفی"
ALERTS_GROUP = "هشدار و سقف مصرف"
CREDIT_GROUP = "مهلت اعتبار"
PAYG_GROUPS = [MAIN_GROUP, ALERTS_GROUP, CREDIT_GROUP]

PRICE_NOTICE = "billing_price_notice"
WARN_HOURS = "billing_warn_hours"
USAGE_CAP = "billing_usage_cap"

PAYG_NOTICE_DEFAULTS: dict[str, str] = {PRICE_NOTICE: "1", WARN_HOURS: "24", USAGE_CAP: "1"}

WARN_HOURS_CHOICES: tuple[tuple[str, str], ...] = (
    ("0", "خاموش"), ("12", "۱۲ ساعت مانده"), ("24", "۲۴ ساعت مانده"), ("48", "۲ روز مانده"), ("72", "۳ روز مانده"),
)

WEB_FIELDS: list[tuple] = [
    (
        WARN_HOURS, "هشدار تمام شدن موجودی", "select",
        "از روی مصرف ۲۴ ساعت اخیر؛ ۳ ساعت مانده هم دوباره می‌رود.", list(WARN_HOURS_CHOICES),
    ),
    (PRICE_NOTICE, "خبر تغییر نرخ به نماینده", "toggle", "با تغییر قیمت پلن یا نرخ اختصاصی، نرخ قبلی و جدید می‌رود"),
    (USAGE_CAP, "سقف مصرف به انتخاب نماینده", "toggle", "با پر شدن سقفی که خودش گذاشته، سرویس‌هایش قطع می‌شود"),
]
BOT_FIELDS: list[tuple[str, str, str]] = [(key, label, kind) for key, label, kind, *_ in WEB_FIELDS]
