"""The «پیشنهاد پلن هنگام تمدید» switch; ``users`` reads it, so this module imports nothing from the services."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

SUGGESTION_KEY = "renewal_suggestion_enabled"
SUGGESTION_DEFAULTS = {SUGGESTION_KEY: "0"}
WEB_FIELDS: list[tuple[str, str, str, str]] = [
    (SUGGESTION_KEY, "پیشنهاد پلن هنگام تمدید", "toggle",
     "ارزان‌ترین پلن مناسب، از روی مصرف مشتری."),
]
BOT_FIELDS: list[tuple[str, str, str]] = [(key, label, kind) for key, label, kind, _help in WEB_FIELDS]


def suggestion_enabled(ui: Mapping[str, Any]) -> bool:
    return str(ui.get(SUGGESTION_KEY) or "").strip().lower() in {"1", "true", "yes", "on"}
