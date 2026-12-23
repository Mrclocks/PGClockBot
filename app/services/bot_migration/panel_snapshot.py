"""What the connected PasarGuard panel holds, read once for a migration check. Nothing is changed there."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from app.services.list_query import extract_list_total

PAGE_SIZE = 500
MAX_PANEL_USERS = 500_000
_READ_ATTEMPTS = 3


class PanelReader(Protocol):
    async def get_users(self, **params: Any) -> dict: ...

    async def get_groups_simple(self, *, cache_max_age: float | None = None) -> list[dict]: ...


class PanelReadError(ValueError):
    """The panel's list could not be read completely; the message is safe to show."""


@dataclass(slots=True)
class PanelSnapshot:
    by_id: dict[int, dict[str, Any]] = field(default_factory=dict)
    by_username: dict[str, dict[str, Any]] = field(default_factory=dict)
    groups: dict[int, str] = field(default_factory=dict)
    # Names in lower case; None when two panel users differ only in letter case.
    _by_folded: dict[str, dict[str, Any] | None] = field(default_factory=dict)

    def add(self, row: dict[str, Any]) -> None:
        raw_id, username = row.get("id"), str(row.get("username") or "").strip()
        if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id <= 0 or not username:
            return
        self.by_id[raw_id] = row
        self.by_username[username] = row
        known, folded = self._by_folded.get(username.lower(), row), username.lower()
        self._by_folded[folded] = row if known is not None and known.get("id") == raw_id else None

    def find(self, username: str) -> dict[str, Any] | None:
        """The user with exactly this name; another letter case counts only when nobody else could be meant."""
        return self.by_username.get(username) or self._by_folded.get(username.lower())


async def _read_users(pg: PanelReader, snapshot: PanelSnapshot) -> bool:
    """Every panel user, oldest first; False when the list moved while it was read."""
    total = 0
    for offset in range(0, MAX_PANEL_USERS, PAGE_SIZE):
        data = await pg.get_users(limit=PAGE_SIZE, offset=offset, sort="created_at", cache_max_age=0)
        rows = data.get("users") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise PanelReadError("پاسخ پنل پاسارگارد برای فهرست کاربران قابل خواندن نبود.")
        reported = int(extract_list_total(data) or 0)
        if reported < total:
            return False
        total = reported
        for row in rows:
            if isinstance(row, dict):
                snapshot.add(row)
        if len(rows) < PAGE_SIZE:
            return len(snapshot.by_id) >= total
    raise PanelReadError("تعداد کاربران پنل بیش از حد مجاز این ابزار است.")


async def read_panel(pg: PanelReader) -> PanelSnapshot:
    for _ in range(_READ_ATTEMPTS):
        snapshot = PanelSnapshot()
        # A user removed between two pages shifts the rest, and one would be passed over: read again.
        if await _read_users(pg, snapshot):
            snapshot.groups = {
                int(group["id"]): str(group.get("name") or group["id"])
                for group in await pg.get_groups_simple(cache_max_age=0) if str(group.get("id") or "").isdigit()
            }
            return snapshot
    raise PanelReadError("فهرست کاربران پنل هنگام خواندن مدام عوض می‌شد؛ چند دقیقهٔ دیگر دوباره امتحان کنید.")
