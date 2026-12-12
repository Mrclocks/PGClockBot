"""A shop's switches for automatic renewal, and the settings group that holds them.

The whole feature and each of its three purchases (renewal, duration pack, volume pack) can be
turned off per shop; all are on by default. A purchase the shop turns off is hidden from the
customer and is not run, but a customer's own choice is kept, so turning it back on resumes it.
``users`` reads this module to build the settings tabs, so it imports only light modules.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.services.auto_renew_timing import TIMING_DEFAULTS, WEB_FIELDS as TIMING_FIELDS

ENABLED_KEY = "auto_renew_enabled"
ACTION_KEYS: dict[str, str] = {
    "renew": "auto_renew_renew_enabled",
    "duration": "auto_renew_duration_enabled",
    "volume": "auto_renew_volume_enabled",
}
OFFER_KEY = "auto_renew_offer_enabled"
SWITCH_DEFAULTS: dict[str, str] = {ENABLED_KEY: "1", **{key: "1" for key in ACTION_KEYS.values()}}
AUTO_RENEW_DEFAULTS: dict[str, str] = {**SWITCH_DEFAULTS, **TIMING_DEFAULTS, OFFER_KEY: "1"}
_OFF = {"0", "false", "off", "no"}

GROUP_TITLE = "تمدید خودکار سرویس"
SWITCH_FIELDS: list[tuple[str, str, str, str]] = [
    (ENABLED_KEY, "تمدید خودکار", "toggle",
     "خاموش: گزینهٔ تمدید خودکار از منوی سرویس‌های مشتری برداشته می‌شود و از کیف پول خریدی انجام نمی‌شود. "
     "انتخاب مشتری‌ها می‌ماند و با روشن کردن دوباره ادامه پیدا می‌کند."),
    (ACTION_KEYS["renew"], "تمدید خودکار با پلن", "toggle", "سرویس با پلن انتخابی مشتری تمدید می‌شود."),
    (ACTION_KEYS["duration"], "افزایش خودکار زمان", "toggle", "با تمام شدن زمان، بستهٔ زمان انتخابی خریده می‌شود."),
    (ACTION_KEYS["volume"], "افزایش خودکار حجم", "toggle", "با تمام شدن حجم، بستهٔ حجم انتخابی خریده می‌شود."),
]
OFFER_FIELD: tuple[str, str, str, str] = (
    OFFER_KEY, "پیشنهاد تمدید خودکار", "toggle",
    "بعد از دومین تمدید دستی یک سرویس، یک بار پیامی با دکمهٔ «روشن کردن تمدید خودکار» برای مشتری می‌رود. "
    "برای هر سرویس فقط یک بار؛ اگر پرداخت با کیف پول یا تمدید با پلن خاموش باشد فرستاده نمی‌شود.",
)
WEB_FIELDS: list[tuple[str, str, str, str]] = [*SWITCH_FIELDS, *TIMING_FIELDS, OFFER_FIELD]
BOT_FIELDS: list[tuple[str, str, str]] = [(key, label, kind) for key, label, kind, _help in WEB_FIELDS]


def _is_on(ui: Mapping[str, Any], key: str) -> bool:
    return str(ui.get(key, "1")).strip().lower() not in _OFF


def offered_actions(ui: Mapping[str, Any]) -> frozenset[str]:
    """The automatic purchases this shop offers; empty when the feature is off."""
    if not _is_on(ui, ENABLED_KEY):
        return frozenset()
    return frozenset(action for action, key in ACTION_KEYS.items() if _is_on(ui, key))
