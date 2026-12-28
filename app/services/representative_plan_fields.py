"""Keys, defaults and fields of the owner's plan switches for representatives; free of database imports."""

from __future__ import annotations

CHANGE_KEY = "reseller_plan_change"
NEXT_KEY = "reseller_next_plan"
END_WARN_KEY = "reseller_end_warn_days"
# Whether representatives may sell sub-representation in their own bots at all.
CHILD_SALES_KEY = "child_sales_allowed"

REPRESENTATIVE_PLAN_DEFAULTS: dict[str, str] = {CHANGE_KEY: "1", NEXT_KEY: "1", END_WARN_KEY: "3", CHILD_SALES_KEY: "1"}
END_WARN_CHOICES: tuple[tuple[str, str], ...] = (
    ("0", "خاموش"), ("1", "۱ روز مانده"), ("3", "۳ روز مانده"), ("5", "۵ روز مانده"), ("7", "۷ روز مانده"),
)

GROUP_TITLE = "تغییر پلن و تمدید"
WEB_FIELDS: list[tuple] = [
    (CHANGE_KEY, "تغییر پلن وسط دوره", "toggle", "نماینده خودش پلن را عوض می‌کند؛ مالک همیشه می‌تواند."),
    (NEXT_KEY, "انتخاب پلن برای دورهٔ بعد", "toggle", "پول و تغییر، هر دو با شروع دورهٔ بعد."),
    (END_WARN_KEY, "هشدار پایان اشتراک", "select", "پیش از پایان دوره در ربات فرستاده می‌شود.", list(END_WARN_CHOICES)),
    (CHILD_SALES_KEY, "فروش پلن زیرمجموعه", "toggle", "نماینده پلن‌های زیرمجموعه را در ربات خودش می‌فروشد."),
]
# The bots call what is sold there «پنل فروش»; the panel names it after who the buyer becomes.
_BOT_LABELS = {CHILD_SALES_KEY: "فروش پنل توسط نماینده"}
BOT_FIELDS: list[tuple[str, str, str]] = [(key, _BOT_LABELS.get(key, label), kind) for key, label, kind, *_ in WEB_FIELDS]
