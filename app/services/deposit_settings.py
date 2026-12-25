"""Settings of the deposit ledger: the same rows on the web and in the bots, per shop."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

GUARD_KEY = "deposit_guard_enabled"
SIMILAR_KEY = "deposit_similar_enabled"
TRACKING_KEY = "deposit_tracking_required"
DEPOSIT_DEFAULTS = {GUARD_KEY: "1", SIMILAR_KEY: "1", TRACKING_KEY: "0"}
_TRUE = frozenset({"1", "true", "yes", "on"})

WEB_FIELDS: list[tuple[str, str, str, str]] = [
    (
        GUARD_KEY,
        "جلوگیری از مصرف دوبارهٔ واریز",
        "toggle",
        "رسیدی که قبلاً مصرف شده دوباره تأیید نمی‌شود.",
    ),
    (
        SIMILAR_KEY,
        "هشدار رسید شبیه",
        "toggle",
        "رسید شبیه، هشدار می‌گیرد و خودکار تأیید نمی‌شود.",
    ),
    (
        TRACKING_KEY,
        "شمارهٔ پیگیری برای تأیید لازم باشد",
        "toggle",
        "بدون شمارهٔ پیگیری تأیید نمی‌شود؛ تأیید خودکار هم خاموش می‌ماند.",
    ),
]
BOT_FIELDS: list[tuple[str, str, str]] = [(key, label, kind) for key, label, kind, _help in WEB_FIELDS]


@dataclass(frozen=True, slots=True)
class DepositRules:
    blocks_reuse: bool
    warns_similar: bool
    needs_tracking: bool


def rules_from(values: Mapping[str, str]) -> DepositRules:
    def is_on(key: str) -> bool:
        return str(values.get(key, DEPOSIT_DEFAULTS[key])).strip().lower() in _TRUE

    return DepositRules(blocks_reuse=is_on(GUARD_KEY), warns_similar=is_on(SIMILAR_KEY), needs_tracking=is_on(TRACKING_KEY))
