"""The shop's switches for what a low trust score changes (see ``trust_limits``); off by default."""

from __future__ import annotations

ENFORCE_KEY = "trust_enforcement_enabled"
AUTO_BLOCK_KEY = "trust_auto_block_enabled"
TRUST_DEFAULTS = {ENFORCE_KEY: "0", AUTO_BLOCK_KEY: "0"}

WEB_FIELDS: list[tuple[str, str, str, str]] = [
    (
        ENFORCE_KEY,
        "محدودیت برای مشتری کم‌اعتماد",
        "toggle",
        "رسید مشتری «مشکوک» و «پرریسک» خودکار تأیید نمی‌شود و هر بار فقط یک رسیدش بررسی می‌شود. مشتری «پرریسک» "
        "نمی‌تواند با رسید پرداخت کند؛ درگاه خودکار و کیف پول برایش باز می‌ماند.",
    ),
    (
        AUTO_BLOCK_KEY,
        "مسدودی خودکار بعد از دو رسید جعلی",
        "toggle",
        "با دو رسید جعلی در ۹۰ روز، مشتری مسدود می‌شود و سرویس‌هایش قطع نمی‌شوند. فروشگاه فقط در ربات خودش مسدود می‌کند؛ "
        "مسدودی پلتفرم برای کل حساب است.",
    ),
]
BOT_FIELDS: list[tuple[str, str, str]] = [(key, label, kind) for key, label, kind, _help in WEB_FIELDS]
