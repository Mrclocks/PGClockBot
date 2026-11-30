"""Which add-on pack can bring an ended service back.

A volume pack does not move the expiry, and a time pack does not add volume. Selling either
one to a service that ran out of the *other* resource takes the customer's money and leaves
the service ended, so it is refused before any order is created.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from app.db.models import UserService
from app.services.formatting import parse_expire

PANEL_EXPIRED_STATUS = "expired"
PANEL_LIMITED_STATUS = "limited"

RENEW_REQUIRED_MESSAGE = "زمان و حجم این سرویس هر دو تمام شده‌اند؛ برای فعال شدن، سرویس را تمدید کنید."
TIME_ENDED_MESSAGE = (
    "زمان این سرویس تمام شده و بستهٔ حجم آن را فعال نمی‌کند؛ بستهٔ زمان بخرید یا سرویس را تمدید کنید."
)
VOLUME_ENDED_MESSAGE = (
    "حجم این سرویس تمام شده و بستهٔ زمان آن را فعال نمی‌کند؛ بستهٔ حجم بخرید یا سرویس را تمدید کنید."
)


@dataclass(frozen=True, slots=True)
class ServiceEnded:
    time_ended: bool
    volume_ended: bool


def addon_refusal(*, is_volume_pack: bool, ended: ServiceEnded) -> str | None:
    """Why the pack cannot reactivate the service (a time pack when not a volume pack), or ``None``."""
    if ended.time_ended and ended.volume_ended:
        return RENEW_REQUIRED_MESSAGE
    if is_volume_pack and ended.time_ended:
        return TIME_ENDED_MESSAGE
    if not is_volume_pack and ended.volume_ended:
        return VOLUME_ENDED_MESSAGE
    return None


def ended_from_cache(service: UserService, *, now: datetime | None = None) -> ServiceEnded:
    """What the last panel sync recorded; an unsynced service is treated as not ended."""
    if service.quota_synced_at is None:
        return ServiceEnded(time_ended=False, volume_ended=False)
    now = now or datetime.now(timezone.utc)
    expire_at = service.quota_expire_at
    if expire_at is not None and expire_at.tzinfo is None:
        expire_at = expire_at.replace(tzinfo=timezone.utc)
    return ServiceEnded(
        time_ended=expire_at is not None and expire_at <= now,
        volume_ended=service.volume_exhausted_at is not None,
    )


def ended_from_panel(info: dict[str, Any], *, now: datetime | None = None) -> ServiceEnded:
    """What the panel reports right now, from a ``validate_service_info`` result."""
    now = now or datetime.now(timezone.utc)
    status = info.get("status")
    expire_at = parse_expire(info.get("expire", info.get("expire_date")))
    if expire_at is not None and expire_at.tzinfo is None:
        expire_at = expire_at.replace(tzinfo=timezone.utc)
    limit = info.get("data_limit")
    used = info.get("used_traffic")
    volume_used_up = isinstance(limit, int) and isinstance(used, int) and 0 < limit <= used
    return ServiceEnded(
        time_ended=status == PANEL_EXPIRED_STATUS or (expire_at is not None and expire_at <= now),
        volume_ended=status == PANEL_LIMITED_STATUS or volume_used_up,
    )
