"""Time a paused service keeps: the expiry to write when a freeze or a staff hold ends.

Both save the seconds left and the panel expiry at the pause, then write an absolute expiry at
the end, so a retry after a lost response writes the same value.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from app.services.formatting import parse_expire


def resume_expire_target(
    *, remaining_seconds: int, frozen_expire: int | None, info: Mapping[str, Any], now: datetime
) -> int:
    """The expiry to write: now plus the time held, plus any change staff made on the panel meanwhile.

    0 means unlimited, only when the panel says so (staff made the service unlimited meanwhile).
    A user something else already enabled has been using its panel time since, so that expiry is
    kept as it is: adding the held time again would count it twice.
    """
    if "expire" not in info and "expire_date" not in info:
        raise ValueError("پاسخ پنل تاریخ انقضا ندارد")
    raw = info.get("expire") if "expire" in info else info.get("expire_date")
    expire = parse_expire(raw)
    if expire is None:
        if raw not in (None, 0, "0", ""):
            raise ValueError("تاریخ انقضای پنل خوانا نیست")
        return 0
    expire_ts = int(expire.timestamp())
    if str(info.get("status") or "").lower() == "active":
        return expire_ts
    staff_change = expire_ts - int(frozen_expire) if frozen_expire else 0
    return max(int(now.timestamp()), int(now.timestamp()) + int(remaining_seconds) + staff_change)
