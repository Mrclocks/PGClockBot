"""The volume of a period staff open from now: the full new volume, on top of what is already used.

PasarGuard counts usage since the account was made. Writing ``used + volume`` in the same call as the new end
date gives the customer exactly ``volume``, needs no right to reset usage, and leaves no half-done renewal when
a call fails. A customer's paid renewal writes the panel the same way (``service_renewals``).

An account whose usage the panel resets by itself (daily, monthly) is the exception: a higher limit would
come back with every reset, so its usage is reset once and the plain volume is written.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.services.service_live_info import validate_service_info

NO_PERIODIC_RESET = "no_reset"
UNREADABLE = "حجم یا مصرف این سرویس از پاسارگارد خوانده نشد؛ چیزی تغییر نکرد. کمی بعد دوباره تلاش کنید"
RESET_DENIED = (
    "مصرف این سرویس در پاسارگارد دوره‌ای صفر می‌شود و نقش شما اجازهٔ صفر کردن مصرف را ندارد؛ تمدید انجام نشد."
)


@dataclass(frozen=True, slots=True)
class FreshPeriod:
    """What to write for a new period; a zero limit or volume is unlimited."""

    volume_bytes: int
    data_limit: int
    used_bytes: int
    lifetime_bytes: int | None
    resets_usage: bool


def fresh_period(info: Mapping[str, Any], volume_bytes: int) -> FreshPeriod:
    """The new period of ``volume_bytes`` for a live panel user; ``ValueError`` when its usage is not readable."""
    live = validate_service_info(dict(info))
    if live.get("error"):
        raise ValueError(UNREADABLE)
    used, volume = int(live["used_traffic"]), max(0, int(volume_bytes))
    is_periodic = str(info.get("data_limit_reset_strategy") or NO_PERIODIC_RESET) != NO_PERIODIC_RESET
    resets_usage = is_periodic and used > 0
    adds_to_used = volume > 0 and not resets_usage
    return FreshPeriod(
        volume_bytes=volume, data_limit=used + volume if adds_to_used else volume, used_bytes=used,
        lifetime_bytes=info.get("lifetime_used_traffic"), resets_usage=resets_usage,
    )
