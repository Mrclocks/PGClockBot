"""What staff turned off by hand in PasarGuard stays off: a payment never turns it back on.

The bot's own reasons for turning something off (a hold, a freeze, an ended subscription) are kept on local
records, and whoever recorded one turns it on again. ``disabled`` on the panel without such a record was
somebody's decision there, so a purchase stops before it takes money, and one that was already paid is written
without changing the state.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

SERVICE_OFF = "این سرویس توسط پشتیبانی خاموش شده است و خرید یا تمدید برای آن ممکن نیست. به پشتیبانی پیام بدهید."
ADMIN_OFF = "ادمین شما در پاسارگارد توسط مدیر خاموش شده است و تمدید ممکن نیست. به مدیر پیام بدهید."
DISABLED = "disabled"


def is_switched_off(info: Mapping[str, Any]) -> bool:
    """Whether a live panel user or admin is off."""
    return str(info.get("status") or "").strip().lower() == DISABLED


def assert_service_switched_on(info: Any) -> None:
    """Refuse a sale on a live panel user that staff turned off."""
    if isinstance(info, Mapping) and is_switched_off(info):
        raise ValueError(SERVICE_OFF)
