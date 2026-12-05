"""Shop settings of the percentage referral reward, without the reward service's own imports.

``users`` and ``bot_setting_values`` read these to build and validate the settings, so this module
imports nothing from the project.
"""

from __future__ import annotations

PERCENT_KEY = "referral_percent"
RENEWALS_KEY = "referral_percent_renewals"
DAYS_KEY = "referral_percent_days"
HOLD_DAYS_KEY = "referral_hold_days"

# A typing slip in the percent must not hand away the whole sale.
MAX_PERCENT = 50
MAX_DAYS = 3650
MAX_HOLD_DAYS = 90
DEFAULT_HOLD_DAYS = 7

REFERRAL_REWARD_DEFAULTS: dict[str, str] = {
    PERCENT_KEY: "0", RENEWALS_KEY: "1", DAYS_KEY: "0", HOLD_DAYS_KEY: str(DEFAULT_HOLD_DAYS),
}
REFERRAL_REWARD_BOUNDS: dict[str, tuple[int, int]] = {
    PERCENT_KEY: (0, MAX_PERCENT), DAYS_KEY: (0, MAX_DAYS), HOLD_DAYS_KEY: (0, MAX_HOLD_DAYS),
}
# (key, label, kind, help) for the web panel; the bot shows the first three.
REFERRAL_REWARD_FIELDS: list[tuple[str, str, str, str]] = [
    (PERCENT_KEY, "پاداش درصدی معرف (درصد)", "number",
     f"این درصد از هر خرید تحویل‌شدهٔ دعوت‌شده به کیف پول معرف در همین فروشگاه واریز می‌شود. ۰ = خاموش، حداکثر {MAX_PERCENT}."),
    (RENEWALS_KEY, "پاداش درصدی برای تمدید و افزودنی", "toggle",
     "خاموش: فقط خرید سرویس تازه پاداش دارد."),
    (DAYS_KEY, "مدت پاداش درصدی (روز از عضویت دعوت‌شده)", "number",
     "خریدهای بعد از این مدت پاداش ندارند. ۰ = بدون محدودیت."),
    (HOLD_DAYS_KEY, "تأخیر واریز پاداش درصدی (روز)", "number",
     "پاداش بعد از این مدت، و هرگز پیش از پایان مهلت لغو سرویس، واریز می‌شود. لغو یا ابطال خرید در این مدت پاداش را لغو می‌کند."),
]
REFERRAL_REWARD_BOT_FIELDS: list[tuple[str, str, str]] = [
    (key, label, kind) for key, label, kind, _help in REFERRAL_REWARD_FIELDS
]
