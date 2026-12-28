"""Keys, defaults and choices of a representative's settings for selling sub-representation; free of database imports."""

from __future__ import annotations

from dataclasses import dataclass

from app.services.representative_plan_fields import END_WARN_CHOICES

SELL_KEY = "child_sales_on"
AUTO_KEY = "child_sales_auto"
WARN_KEY = "child_end_warn_days"
CHILD_SALES_DEFAULTS: dict[str, str] = {SELL_KEY: "1", AUTO_KEY: "0", WARN_KEY: "3"}
# The «buy_reseller» gate of ``terms.GATE_META`` in the shop's own settings.
TERMS_ON, TERMS_TEXT = "terms_buy_reseller_enabled", "terms_buy_reseller_text"
TERMS_BUTTON, TERMS_REASKS = "terms_buy_reseller_btn", "terms_buy_reseller_reaccept"
TERMS_DEFAULTS: dict[str, str] = {TERMS_ON: "0", TERMS_TEXT: "", TERMS_BUTTON: "موافقم", TERMS_REASKS: "1"}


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
_BY_KEY = {field.key: field for field in SALES_FIELDS}
# The settings page: a title and its fields as the panel's settings groups describe them (key, label, kind, help, choices).
SETTING_SECTIONS: tuple[tuple[str, tuple[tuple, ...]], ...] = (
    ("درخواست و ساخت", (
        (SELL_KEY, _BY_KEY[SELL_KEY].label, "toggle", _BY_KEY[SELL_KEY].note),
        (AUTO_KEY, "تأیید خودکار", "toggle", _BY_KEY[AUTO_KEY].note),
    )),
    ("قوانین درخواست", (
        (TERMS_ON, "نمایش قوانین", "toggle", "خریدار پیش از ثبت درخواست می‌پذیرد"),
        (TERMS_TEXT, "متن قوانین", "textarea", "تا متنی ننویسید چیزی پرسیده نمی‌شود"),
        (TERMS_BUTTON, "متن دکمه موافقت", "text", ""),
        (TERMS_REASKS, "پذیرش دوباره بعد از تغییر متن", "toggle", "اگر متن قوانین عوض شود دوباره موافقت بگیر"),
    )),
    ("پلن و تمدید", (
        (WARN_KEY, _BY_KEY[WARN_KEY].label, "select", _BY_KEY[WARN_KEY].note, _BY_KEY[WARN_KEY].choices),
    )),
)
