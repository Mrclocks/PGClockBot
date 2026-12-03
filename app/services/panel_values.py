"""Read single values of a PasarGuard user answer defensively: a malformed field becomes None."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.services.formatting import parse_expire


def panel_time(value: Any) -> datetime | None:
    """A panel timestamp as aware UTC; the panel sends UTC without an offset."""
    moment = parse_expire(value)
    if moment is None:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def byte_count(value: Any) -> int | None:
    """A non-negative integer byte count, or None (``bool`` is refused although it is an ``int``)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value
