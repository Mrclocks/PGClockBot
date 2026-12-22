"""PasarGuard users in memory that answer bulk changes as the panel does: one transaction per call."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from tests.pg_platform_account import OWNER_ROLE

GB = 1024**3
EXPIRES = datetime(2027, 3, 1, 12, 0, tzinfo=timezone.utc)


def panel_user(user_id: int, **fields: Any) -> dict[str, Any]:
    return {"id": user_id, "username": f"u{user_id}", "status": "active", "expire": EXPIRES.isoformat(),
            "data_limit": 10 * GB, "group_ids": [1], "admin": {"username": "root"}, **fields}


class BulkPanel:
    """``lose_answer``: what happens to the next write whose answer never comes back (``applied`` or ``dropped``)."""

    def __init__(self, users: list[dict[str, Any]], role: dict[str, Any] | None = None) -> None:
        self.users = {user["id"]: user for user in users}
        self.role = role or OWNER_ROLE
        self.lose_answer: str | None = None
        self.write_error: Exception | None = None
        self.read_error: Exception | None = None
        self.writes: list[tuple[Any, ...]] = []

    async def get_current_admin(self) -> dict[str, Any]:
        return {"id": 1, "username": "root", "role": self.role}

    async def get_groups_simple(self) -> list[dict[str, Any]]:
        return [{"id": 1, "name": "یک"}, {"id": 2, "name": "<b>دو</b>"}]

    async def get_admins_simple(self) -> list[dict[str, Any]]:
        return [{"id": 1, "username": "root"}, {"id": 2, "username": "ali"}]

    async def get_users(self, *, limit: int, offset: int, sort: str = "", **filters: Any) -> dict[str, Any]:
        if self.read_error:
            raise self.read_error
        rows = [u for u in self.users.values() if filters.get("status") in (None, u["status"])
                and filters.get("admin") in (None, u["admin"]["username"])
                and (filters.get("group") is None or filters["group"] in u["group_ids"])]
        return {"users": rows[offset:offset + limit], "total": len(rows)}

    async def list_users_by_ids(self, ids: list[int]) -> dict[str, Any]:
        if self.read_error:
            raise self.read_error
        rows = [dict(self.users[i]) for i in ids if i in self.users]
        return {"users": rows, "total": len(rows)}

    def _write(self, call: tuple[Any, ...], apply: Any) -> dict[str, Any]:
        self.writes.append(call)
        if self.write_error:
            raise self.write_error
        lost, self.lose_answer = self.lose_answer, None
        if lost != "dropped":
            apply()
        if lost:
            raise httpx.ReadTimeout("no answer")
        return {"detail": "ok"}

    async def bulk_change_users(self, field: str, user_ids: list[int], amount: int) -> dict[str, Any]:
        def apply() -> None:
            for user in (self.users[i] for i in user_ids):
                if field == "expire" and user["expire"]:
                    moved = datetime.fromisoformat(user["expire"]) + timedelta(seconds=amount)
                    user["expire"] = moved.isoformat()
                elif field == "data_limit" and user["data_limit"] and user["data_limit"] > -amount:
                    user["data_limit"] += amount

        return self._write((field, tuple(user_ids), amount), apply)

    async def bulk_change_groups(self, user_ids: list[int], group_ids: list[int], *, add: bool) -> dict[str, Any]:
        def apply() -> None:
            for user in (self.users[i] for i in user_ids):
                kept = set(user["group_ids"])
                user["group_ids"] = sorted(kept | set(group_ids) if add else kept - set(group_ids))

        return self._write(("add" if add else "remove", tuple(user_ids), tuple(group_ids)), apply)
