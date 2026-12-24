"""Short-lived in-process cache for sidebar unread, waiting work and the inbox badge count."""

from __future__ import annotations

import time
from typing import Any

from app.services.nav_work_counts import NO_WORK, WorkCounts

_TTL_SEC = 20.0
_MAX = 256
# (monotonic_ts, tickets_unread, inbox_count, cancel_alert, waiting work)
_STORE: dict[str, tuple[float, int, int, bool, WorkCounts]] = {}


def sidebar_cache_key(staff: dict[str, Any] | None) -> str:
    user = staff or {}
    role = str(user.get("role") or "")
    if role == "admin":
        return "admin"
    if role == "reseller":
        return f"reseller:{int(user.get('bot_user_id') or 0)}"
    if role == "pg_staff":
        return f"pg_staff:{int(user.get('pg_staff_id') or 0)}"
    if role == "principal":
        pid = user.get("org_principal_id") or user.get("principal_id") or 0
        return f"principal:{int(pid)}"
    return f"staff:{role}"


def peek_sidebar_counts(key: str) -> tuple[int, int, bool] | None:
    hit = _STORE.get(key)
    if not hit:
        return None
    ts, unread, inbox_count, cancel_alert, _work = hit
    if time.monotonic() - ts > _TTL_SEC:
        _STORE.pop(key, None)
        return None
    return int(unread), int(inbox_count), bool(cancel_alert)


def peek_work_counts(key: str) -> WorkCounts:
    """The waiting work stored with the counts of ``peek_sidebar_counts``."""
    hit = _STORE.get(key)
    return hit[4] if hit else NO_WORK


def store_sidebar_counts(
    key: str, unread: int, inbox_count: int, cancel_alert: bool = False, *, work: WorkCounts = NO_WORK
) -> None:
    if len(_STORE) >= _MAX:
        oldest = min(_STORE, key=lambda k: _STORE[k][0])
        _STORE.pop(oldest, None)
    _STORE[key] = (
        time.monotonic(),
        int(unread or 0),
        max(0, int(inbox_count or 0)),
        bool(cancel_alert),
        work,
    )


def invalidate_sidebar_counts(key: str | None = None) -> None:
    if key:
        _STORE.pop(key, None)
        return
    _STORE.clear()


def clear_sidebar_counts() -> None:
    """Forget every cached count (the «پاک کردن کش‌ها» tool); the next page reads them again."""
    _STORE.clear()
