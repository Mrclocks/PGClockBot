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
        "رسید مشتری کم‌اعتماد دستی بررسی می‌شود؛ مشتری پرریسک رسید نمی‌فرستد.",
    ),
    (
        AUTO_BLOCK_KEY,
        "مسدودی خودکار بعد از دو رسید جعلی",
        "toggle",
        "دو رسید جعلی در ۹۰ روز؛ سرویس‌های مشتری قطع نمی‌شوند.",
    ),
]
BOT_FIELDS: list[tuple[str, str, str]] = [(key, label, kind) for key, label, kind, _help in WEB_FIELDS]
