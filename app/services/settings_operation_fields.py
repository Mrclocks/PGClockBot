"""Operational settings offered in the bot settings: customer usage alerts, action center, sales state.

The same keys, labels and kinds as the web settings groups of the same names. Number bounds
match what the consumers accept, so a value saved from the bot means the same as one saved
from the web.
"""

from __future__ import annotations

from app.services.alert_thresholds import (
    TIME_UNIT_KEY,
    TIME_VALUE_KEY,
    TRAFFIC_UNIT_KEY,
    TRAFFIC_VALUE_KEY,
    UNIT_DAY,
    UNIT_GB,
    UNIT_PERCENT,
    VALUE_LIMITS,
)
from app.services.auto_renew_settings import BOT_FIELDS as AUTO_RENEW_BOT_FIELDS
from app.services.auto_renew_timing import TIMING_BOUNDS
from app.services.trial_guard import MAX_WAIT_MINUTES
from app.services.trial_limits import (
    INTERVAL_BOUNDS as TRIAL_INTERVAL_BOUNDS,
    INTERVAL_KEY as TRIAL_INTERVAL_KEY,
    LIMIT_BOUNDS as TRIAL_LIMIT_BOUNDS,
    LIMIT_KEY as TRIAL_LIMIT_KEY,
)
from app.services.unpaid_order_settings import BOT_FIELDS as UNPAID_REMINDER_BOT_FIELDS, REMINDER_BOUNDS

# (key, short label, kind) — the shape of every bot settings field.
Field = tuple[str, str, str]

MAX_EXPIRE_WINDOW_DAYS = 365
MAX_RECEIPT_MATCH_MINUTES = 7 * 24 * 60

USAGE_ALERT_FIELDS: list[Field] = [
    ("user_alert_low_enabled", "ارسال خودکار هشدار کمبود", "toggle"),
    (TRAFFIC_VALUE_KEY, "هشدار وقتی حجم کمتر از", "number"),
    (TRAFFIC_UNIT_KEY, "واحد آستانهٔ حجم", "select"),
    (TIME_VALUE_KEY, "هشدار وقتی زمان کمتر از", "number"),
    (TIME_UNIT_KEY, "واحد آستانهٔ زمان", "select"),
    ("user_alert_time_text", "متن هشدار کمبود زمان", "textarea"),
    ("user_alert_traffic_text", "متن هشدار کمبود حجم", "textarea"),
    ("user_alert_price_preview_enabled", "نمایش قیمت تمدید در هشدار", "toggle"),
    ("first_use_nudge_enabled", "پیام کمکی سرویس بدون مصرف", "toggle"),
    ("first_connect_notice_enabled", "پیام تبریک اولین اتصال", "toggle"),
    ("first_connect_text", "متن تبریک اولین اتصال", "textarea"),
    *UNPAID_REMINDER_BOT_FIELDS,
]

# Same keys as the web «تمدید خودکار سرویس» group; a shop has its own copy.
AUTO_RENEW_FIELDS: list[Field] = list(AUTO_RENEW_BOT_FIELDS)

OPERATIONS_FIELDS: list[Field] = [
    ("action_center_expire_days", "پنجرهٔ نزدیک انقضا (روز)", "number"),
    ("one_tap_renew_enabled", "دکمهٔ تمدید در هشدارها", "toggle"),
    ("funnel_tracking_enabled", "ثبت رفتار کاربر", "toggle"),
]

# Same key as the web «تنظیمات نمایندگی › ظرفیت».
RESELLER_CAPACITY_FIELDS: list[Field] = [("capacity_warn_pct", "هشدار پر شدن ظرفیت (٪)", "number")]

# Platform-wide: the one panel link is watched once for every shop.
PG_LINK_HEALTH_FIELDS: list[Field] = [
    ("pg_link_watchdog_enabled", "پایش خودکار ارتباط", "toggle"),
    ("pg_link_alerts_enabled", "اعلان قطع و وصل", "toggle"),
    ("pg_node_alerts_enabled", "اعلان قطع و وصل نودها", "toggle"),
]

SALES_STATE_FIELDS: list[Field] = [
    ("shop_maintenance_enabled", "حالت تعمیرات فروشگاه", "toggle"),
    ("shop_maintenance_text", "متن حالت تعمیرات", "textarea"),
]

RECEIPT_MATCH_FIELDS: list[Field] = [
    ("receipt_auto_match_enabled", "پیشنهاد تطبیق رسیدهای هم‌مبلغ", "toggle"),
    ("receipt_match_window_minutes", "بازهٔ تطبیق (دقیقه)", "number"),
]

# Same keys as the web «رسیدها» section; they apply while «تأیید خودکار رسید» is on.
AUTO_APPROVE_AFTER_FIELDS: list[Field] = [
    ("auto_approve_after_minutes", "مهلت تأیید خودکار (دقیقه، ۰ = فوری)", "number"),
    ("auto_approve_after_max_amount", "سقف مبلغ (تومان، ۰ = بدون سقف)", "number"),
    ("auto_approve_after_returning_only", "فقط مشتریان با خرید قبلی", "toggle"),
]

STARS_FIELDS: list[Field] = [
    ("stars_toman_per_star", "تومان هر استارز", "number"),
    ("stars_title", "عنوان فاکتور", "text"),
    ("stars_description", "توضیح فاکتور", "text"),
]

# The one conversion setting shared by every asset; each asset's own rule has its editor (crypto_rate_editor).
CRYPTO_RATE_FIELDS: list[Field] = [
    ("crypto_quote_minutes", "اعتبار نرخ (دقیقه)", "number"),
]

# The general settings of the payment methods that are lists (cards, payment links, API gateways,
# crypto wallets); the entries themselves are edited in their list, as in the web form.
PSP_LINK_MODE_KEY = "psp_checkout_link_mode"
PSP_LINK_MODE_CHOICES: tuple[tuple[str, str], ...] = (("direct", "آدرس خود درگاه"), ("panel", "آدرس پنل فروشگاه"))
CARD_FIELDS: list[Field] = [
    ("payment_cards_random", "نمایش کارت تصادفی", "toggle"),
    ("card_pay_text", "راهنمای پرداخت", "textarea"),
]
LINK_GATEWAY_FIELDS: list[Field] = [("gateway_pay_text", "راهنما", "textarea")]
PSP_FIELDS: list[Field] = [
    (PSP_LINK_MODE_KEY, "لینک دکمهٔ درگاه", "select"),
    ("psp_pay_text", "راهنما", "textarea"),
]
CRYPTO_WALLET_FIELDS: list[Field] = [("crypto_pay_text", "راهنما", "textarea")]

WALLET_TOPUP_FIELDS: list[Field] = [
    ("wallet_topup_presets", "مبالغ آمادهٔ شارژ (تومان، با کاما)", "text"),
]

TRIAL_QUOTA_FIELDS: list[Field] = [
    (TRIAL_LIMIT_KEY, "تعداد تست هر نفر", "number"),
    (TRIAL_INTERVAL_KEY, "فاصلهٔ دو تست (روز)", "number"),
]
TRIAL_MIN_AGE_FIELD: Field = ("trial_min_account_minutes", "حداقل سن حساب (دقیقه، ۰ = خاموش)", "number")

# Whole-number bounds of the fields above.
OPERATION_NUMBER_BOUNDS: dict[str, tuple[int, int]] = {
    # The widest range of the threshold's units; readers clamp to the chosen unit (alert_thresholds).
    TRAFFIC_VALUE_KEY: (VALUE_LIMITS[UNIT_PERCENT][0], VALUE_LIMITS[UNIT_GB][1]),
    TIME_VALUE_KEY: (VALUE_LIMITS[UNIT_PERCENT][0], VALUE_LIMITS[UNIT_DAY][1]),
    "action_center_expire_days": (1, MAX_EXPIRE_WINDOW_DAYS),
    "capacity_warn_pct": (1, 100),
    "receipt_match_window_minutes": (1, MAX_RECEIPT_MATCH_MINUTES),
    "trial_min_account_minutes": (0, MAX_WAIT_MINUTES),
    TRIAL_LIMIT_KEY: TRIAL_LIMIT_BOUNDS,
    TRIAL_INTERVAL_KEY: TRIAL_INTERVAL_BOUNDS,
    **TIMING_BOUNDS,
    **REMINDER_BOUNDS,
}

# The unit of each alert threshold, with the web's labels; only the chosen unit is compared.
ALERT_UNIT_OPTIONS: dict[str, tuple[tuple[str, str], ...]] = {
    TRAFFIC_UNIT_KEY: ((UNIT_PERCENT, "درصد"), (UNIT_GB, "گیگ")),
    TIME_UNIT_KEY: ((UNIT_PERCENT, "درصد"), (UNIT_DAY, "روز")),
}
