"""Which settings each API payment gateway provider uses, and the rule shown under its key.

The same table as ``app/web/static/psp-fields.js``, which hides the other fields in the web
form; the bot asks only for these. A field not listed in ``FIELD_PROVIDERS`` (name, provider,
enabled) is shared by every provider. ``tests/test_psp_provider_fields.py`` keeps the two copies
equal.
"""

from __future__ import annotations

# (provider, Persian label) in the order the web select lists them.
PROVIDERS: tuple[tuple[str, str], ...] = (
    ("zarinpal", "زرین‌پال"),
    ("sunpay", "سان‌پی (SunPay)"),
    ("tonpays", "تون‌پیز (TonPays)"),
    ("tetraminator", "تترامیناتور (Tetraminator)"),
    ("blupal", "بلوپال (BluPal)"),
    ("aqayepardakht", "آقای پرداخت"),
    ("abangateway", "آبان گیت وی (AbanGateway)"),
    ("nowpayments", "ناوپیمنتس (NOWPayments، ارز دیجیتال)"),
    ("cubepay", "کیوب‌پی (CubePay)"),
    ("variza", "واریزا (Variza)"),
    ("atlaspay", "اطلس‌پی (AtlasPay)"),
    ("mock", "Mock (فقط تست محلی)"),
)

# Field -> providers that use it.
FIELD_PROVIDERS: dict[str, tuple[str, ...]] = {
    "merchant": ("zarinpal",),
    "api_key": ("sunpay", "tonpays", "tetraminator", "blupal", "aqayepardakht", "abangateway", "nowpayments", "cubepay", "variza", "atlaspay",),
    "sandbox": ("zarinpal", "aqayepardakht",),
    "pay_url": ("sunpay",),
    "request_method": ("sunpay",),
    "blupal_url": ("blupal",),
    "variza_url": ("variza",),
    "webhook_secret": ("tonpays", "abangateway", "nowpayments", "variza",),
    "note_tetraminator": ("tetraminator",),
    "note_blupal": ("blupal",),
    "note_aqayepardakht": ("aqayepardakht",),
    "note_abangateway": ("abangateway",),
    "note_nowpayments": ("nowpayments",),
    "note_cubepay": ("cubepay",),
    "note_variza": ("variza",),
}

# One rule each provider enforces only when a customer pays; \u2066…\u2069 keeps a Latin key prefix left-to-right.
NOTES: dict[str, str] = {
    "note_tetraminator": (
        "به آدرس عمومی HTTPS پنل نیاز دارد. مبلغ فاکتور به تومان فرستاده می‌شود."
    ),
    "note_aqayepardakht": (
        "کد پین درگاه را از پنل آقای پرداخت در همین کادر وارد کنید. مبلغ به تومان فرستاده می‌شود. حالت آزمایشی را فقط برای تست روشن کنید: پین لازم ندارد و پولی جابه‌جا نمی‌شود، ولی پرداخت آزمایشی هم سفارش را تأیید می‌کند."
    ),
    "note_abangateway": (
        "کلید API (\u2066ag_live_\u2069 یا \u2066ag_test_\u2069) و کلید امضای وب‌هوک را از پنل آبان گیت وی بردارید. به آدرس عمومی HTTPS پنل نیاز دارد."
    ),
    "note_nowpayments": (
        "کلید API و \u2066IPN Secret\u2069 را از داشبورد NOWPayments بردارید و IPN Secret را در «رمز وب‌هوک» بگذارید. مبلغ با نرخ تتر (\u2066USDT\u2069) تنظیمات ارز دیجیتال به دلار تبدیل می‌شود. به آدرس عمومی HTTPS پنل نیاز دارد."
    ),
    "note_cubepay": (
        "توکن API را از ربات مدیریت فروشندهٔ کیوب‌پی بگیرید. به آدرس عمومی HTTPS پنل نیاز دارد. مبلغ به ریال فرستاده می‌شود."
    ),
    "note_variza": (
        "توکن API و رمز وب‌هوک (\u2066Webhook Secret\u2069) را از پنل واریزا بردارید؛ بدون رمز وب‌هوک لینک پرداخت ساخته نمی‌شود. به آدرس عمومی HTTPS پنل نیاز دارد."
    ),
    "note_blupal": (
        "فقط کلید واقعی بلوپال پذیرفته می‌شود که با \u2066blu_live_\u2069 شروع می‌شود. مبلغ هر پرداخت باید بین ۱۰٬۰۰۰ و ۵۰٬۰۰۰٬۰۰۰ تومان باشد."
    ),
}
