"""What a plan change writes on the panel when the period keeps running (the ``difference`` way).

The end date and the usage stay. The volume grows by what the new plan has above the old one, so packs and
volume carried from an earlier period stay the customer's. The ``fresh`` way is an ordinary renewal that
carries nothing, so it has no arithmetic of its own.
"""

from __future__ import annotations

import time
from datetime import timezone
from typing import Any

from app.services.formatting import (
    format_bytes,
    format_expire_short,
    hold_duration_from_info,
    is_on_hold_status,
    parse_expire,
)
from app.services.plan_change_notes import DIFFERENCE_TERMS_VERSION, WAY_DIFFERENCE
from app.services.plan_hwid import renewal_device_payload, renewal_device_summary
from app.services.service_live_info import validate_service_info

PERIOD_ENDED = "دورهٔ این سرویس تمام شده است؛ آن را تمدید کنید."
UNREADABLE = "اطلاعات زمان یا حجم سرویس کامل نیست؛ دوباره به‌روزرسانی کنید"


def is_in_period(terms: dict | None) -> bool:
    """Whether frozen order terms change the running period instead of opening a new one."""
    return bool(terms) and terms.get("way") == WAY_DIFFERENCE and terms.get("version") == DIFFERENCE_TERMS_VERSION


def live_expire(info: dict) -> int | None:
    """The end of the service in seconds; None for unlimited time or a service that has not started."""
    moment = parse_expire(info.get("expire", info.get("expire_date")))
    if moment is None:
        return None
    return int((moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).timestamp())


def checked_info(info: dict) -> dict:
    info = validate_service_info(info)
    if info.get("error"):
        raise ValueError(UNREADABLE)
    return info


def change_result(info: dict, terms: dict, *, now: int | None = None) -> dict[str, Any]:
    """The absolute panel target of a change inside the period, and what a preview shows of it."""
    info = checked_info(info)
    now = int(time.time()) if now is None else int(now)
    expire = live_expire(info)
    if expire is not None and expire <= now:
        raise ValueError(PERIOD_ENDED)
    old_limit = int(info["data_limit"] or 0)
    added = terms.get("added_bytes")
    # Unlimited stays unlimited, whatever was agreed when the volume was still finite.
    new_limit = old_limit + int(added) if added is not None and old_limit else 0
    payload: dict[str, Any] = {"status": "active", "data_limit": new_limit, "expire": expire or 0}
    hold_seconds = hold_duration_from_info(info) if is_on_hold_status(info.get("status")) and expire is None else None
    if hold_seconds:
        payload.update(status="on_hold", on_hold_expire_duration=int(hold_seconds))
    payload.update(renewal_device_payload(terms))
    remaining = max(0, new_limit - int(info["used_traffic"])) if new_limit else None
    rows = [("حجم مانده بعد از تغییر", "نامحدود" if remaining is None else format_bytes(remaining))]
    if expire is not None:
        rows.append(("تاریخ پایان", f"{format_expire_short(expire)} (بدون تغییر)"))
    device_rows, warnings = renewal_device_summary(info.get("hwid_limit"), terms)
    return {
        "payload": payload, "previous_limit": old_limit, "rows": [*rows, *device_rows], "warnings": warnings,
        "result_remaining_bytes": remaining,
    }
