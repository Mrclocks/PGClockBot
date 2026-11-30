"""Editable texts of the purchase invoice shown above the payment methods.

Each row label and the title is a setting of its own; a blank value keeps the built-in
text, so the invoice looks exactly as before until a shop edits it. Values may carry
premium (custom) emoji. ``checkout_summary`` renders them; this module holds only the
keys, defaults and settings fields, so ``rich_text`` can list the keys without a cycle.
"""

from __future__ import annotations

# Replaced with the order number in both titles.
ORDER_ID_PLACEHOLDER = "{order_id}"

TITLE_KEY = "checkout_title"
BULK_TITLE_KEY = "checkout_title_bulk"
PLAN_KEY = "checkout_label_plan"
DURATION_KEY = "checkout_label_duration"
VOLUME_KEY = "checkout_label_volume"
QUANTITY_KEY = "checkout_label_quantity"
PRICE_KEY = "checkout_label_price"
SERVICE_NAME_KEY = "checkout_label_service_name"
DISCOUNT_KEY = "checkout_label_discount"
AUTO_DISCOUNT_KEY = "checkout_label_auto_discount"
RANDOM_DISCOUNT_KEY = "checkout_label_random_discount"
AMOUNT_KEY = "checkout_label_amount"
CASHBACK_KEY = "checkout_label_cashback"

CHECKOUT_TEXT_DEFAULTS: dict[str, str] = {
    TITLE_KEY: "🧾 سفارش #{order_id}",
    BULK_TITLE_KEY: "🧾 سفارش عمده #{order_id}",
    PLAN_KEY: "💎 پلن",
    DURATION_KEY: "⏱ مدت",
    VOLUME_KEY: "📦 حجم",
    QUANTITY_KEY: "🔢 تعداد",
    PRICE_KEY: "🏷 قیمت",
    SERVICE_NAME_KEY: "✏️ نام سرویس",
    DISCOUNT_KEY: "🏷 تخفیف",
    AUTO_DISCOUNT_KEY: "🏷 تخفیف خودکار",
    RANDOM_DISCOUNT_KEY: "🏷 تخفیف تصادفی",
    AMOUNT_KEY: "💰 مبلغ قابل پرداخت",
    CASHBACK_KEY: "🎁 کش‌بک این خرید",
}
CHECKOUT_TEXT_KEYS: frozenset[str] = frozenset(CHECKOUT_TEXT_DEFAULTS)

_LABELS: dict[str, str] = {
    TITLE_KEY: "عنوان فاکتور",
    BULK_TITLE_KEY: "عنوان فاکتور عمده",
    PLAN_KEY: "برچسب پلن",
    DURATION_KEY: "برچسب مدت",
    VOLUME_KEY: "برچسب حجم",
    QUANTITY_KEY: "برچسب تعداد",
    PRICE_KEY: "برچسب قیمت",
    SERVICE_NAME_KEY: "برچسب نام سرویس",
    DISCOUNT_KEY: "برچسب تخفیف",
    AUTO_DISCOUNT_KEY: "برچسب تخفیف خودکار",
    RANDOM_DISCOUNT_KEY: "برچسب تخفیف تصادفی",
    AMOUNT_KEY: "برچسب مبلغ قابل پرداخت",
    CASHBACK_KEY: "برچسب کش‌بک",
}
_TITLE_HELP = "یک خط. {order_id} = شماره سفارش. خالی = متن پیش‌فرض. ایموجی پریمیوم را از ربات بفرستید."
_LABEL_HELP = "یک خط؛ ایموجی اول خط بیرون از متن پررنگ می‌ماند. خالی = متن پیش‌فرض."

CHECKOUT_TEXTS_GROUP = "متن فاکتور خرید"

_AMOUNT_ROW_KEYS = (DISCOUNT_KEY, AUTO_DISCOUNT_KEY, RANDOM_DISCOUNT_KEY, AMOUNT_KEY, CASHBACK_KEY)
# (key, label, kind) for the bot settings menus, in two short screens: the order, then the money.
CHECKOUT_ORDER_BOT_FIELDS: list[tuple[str, str, str]] = [
    (key, _LABELS[key], "text") for key in CHECKOUT_TEXT_DEFAULTS if key not in _AMOUNT_ROW_KEYS
]
CHECKOUT_AMOUNT_BOT_FIELDS: list[tuple[str, str, str]] = [(key, _LABELS[key], "text") for key in _AMOUNT_ROW_KEYS]
# (key, label, kind, help) for the web settings tab.
CHECKOUT_WEB_FIELDS: list[tuple[str, str, str, str]] = [
    (key, _LABELS[key], "text", _TITLE_HELP if key in (TITLE_KEY, BULK_TITLE_KEY) else _LABEL_HELP)
    for key in CHECKOUT_TEXT_DEFAULTS
]
