"""The «تمدید از دسته‌های دیگر» setting, without the renewal's own imports.

``users`` reads it to build the settings tabs, so this module imports nothing from the services.
Off by default: a service renews only onto the plans of its own category (``renewal_category``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

OTHER_CATEGORY_KEY = "renewal_other_category"
RENEWAL_CATEGORY_DEFAULTS = {OTHER_CATEGORY_KEY: "0"}
_ON = {"1", "true", "yes", "on"}

GROUP_TITLE = "تمدید سرویس"
WEB_FIELDS: list[tuple[str, str, str, str]] = [
    (OTHER_CATEGORY_KEY, "تمدید از دسته‌های دیگر", "toggle",
     "روشن: تمدید با پلن هر دسته‌ای؛ با پلن دستهٔ دیگر، سرویس روی گروه‌های پلن جدید از نو شروع می‌شود و "
     "مانده منتقل نمی‌شود. خاموش: فقط پلن‌های دستهٔ خود سرویس."),
]
BOT_FIELDS: list[tuple[str, str, str]] = [(key, label, kind) for key, label, kind, _help in WEB_FIELDS]


def allows_other_category(ui: Mapping[str, Any] | None) -> bool:
    """Whether this shop lets a service renew onto another category's plan."""
    raw = (ui or {}).get(OTHER_CATEGORY_KEY, RENEWAL_CATEGORY_DEFAULTS[OTHER_CATEGORY_KEY])
    return str(raw or "").strip().lower() in _ON
