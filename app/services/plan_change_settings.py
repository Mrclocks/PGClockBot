"""The «تغییر پلن وسط دوره» switch of a shop, without the imports of the plan change itself.

Off by default: until a shop turns it on, a customer reaches another plan only by renewing onto it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

ENABLED_KEY = "plan_change_enabled"
PLAN_CHANGE_DEFAULTS = {ENABLED_KEY: "0"}
_ON = {"1", "true", "yes", "on"}

WEB_FIELDS: list[tuple[str, str, str, str]] = [
    (ENABLED_KEY, "تغییر پلن وسط دوره", "toggle", "مشتری با پرداخت تفاوت قیمت به پلن گران‌تر می‌رود."),
]
BOT_FIELDS: list[tuple[str, str, str]] = [(key, label, kind) for key, label, kind, _help in WEB_FIELDS]


def allows_plan_change(ui: Mapping[str, Any] | None) -> bool:
    """Whether this shop lets a customer move to a dearer plan before the period ends."""
    raw = (ui or {}).get(ENABLED_KEY, PLAN_CHANGE_DEFAULTS[ENABLED_KEY])
    return str(raw or "").strip().lower() in _ON
