"""A small PasarGuard stand-in that keeps admins and applies their limits like the panel does."""

from __future__ import annotations

from typing import Any

from app.services.billing import GB
from app.services.pasarguard import PasarGuardError

SAFE_ROLE = {"id": 5, "name": "reseller", "is_owner": False, "permissions": {}, "limits": {}, "disconnect_users_when_limited": True}


class FakeFamilyPanel:
    def __init__(self) -> None:
        self.admins: dict[str, dict[str, Any]] = {}
        self.roles: dict[int, dict[str, Any]] = {5: dict(SAFE_ROLE)}
        # username -> error raised by the next modify calls; ``after`` errors are raised once the write is done.
        self.refuse: dict[str, Exception] = {}
        self.lose_answer: dict[str, Exception] = {}
        self.unreadable: set[str] = set()
        self.groups = {1: "تانل", 2: "مستقیم"}
        self.highest_family_gb = 0
        # The bot's own panel account.
        self.account: dict[str, Any] = {"username": "root", "role": {"id": 1, "name": "owner", "is_owner": True}}
        self.writes: list[tuple[str, dict[str, Any]]] = []
        self.customers: list[dict[str, Any]] = []

    def add(self, username: str, *, gb: int = 0, users: int = 0, used_gb: int = 0, user_count: int = 0) -> None:
        self.admins[username] = {
            "id": len(self.admins) + 10, "username": username, "status": "active", "data_limit": gb * GB or None,
            "permission_overrides": {"max_users": users} if users else None, "used_traffic": used_gb * GB,
            "total_users": user_count, "role": dict(self.roles[5]), "password": "",
        }
        self._measure()

    def _measure(self) -> None:
        limits = [admin["data_limit"] for admin in self.admins.values()]
        total = 10**9 if any(limit is None for limit in limits) else sum(limits) // GB
        self.highest_family_gb = max(self.highest_family_gb, total)

    def add_customer(self, admin: str, user_id: int, *, gb: int, used_gb: int = 0, status: str = "active") -> None:
        self.customers.append({
            "id": user_id, "username": f"u{user_id}", "admin": admin, "status": status, "data_limit": gb * GB,
            "used_traffic": used_gb * GB,
        })

    async def get_users(self, *, admin: str, limit: int, offset: int) -> dict[str, Any]:
        if admin in self.unreadable:
            raise PasarGuardError("timeout")
        rows = [dict(user) for user in self.customers if user["admin"] == admin]
        return {"users": rows[offset:offset + limit], "total": len(rows)}

    async def list_users_of_admin(self, username: str, *, limit: int, offset: int) -> dict[str, Any]:
        return await self.get_users(admin=username, limit=limit, offset=offset)

    async def list_users_by_ids(self, ids: list[int]) -> dict[str, Any]:
        return {"users": [dict(user) for user in self.customers if user["id"] in ids]}

    async def set_owner_by_id(self, user_id: int, admin_username: str) -> dict[str, Any]:
        """Like PasarGuard: what the user used moves between the owners' counters, unless nobody owned them."""
        if admin_username in self.refuse:
            raise self.refuse[admin_username]
        await self.get_user_by_id(user_id)
        user = self.customer(user_id)
        old = user["admin"]
        if old in self.admins and old != admin_username:
            self.admins[old]["used_traffic"] -= user["used_traffic"]
        if old and old != admin_username and admin_username in self.admins:
            self.admins[admin_username]["used_traffic"] += user["used_traffic"]
        user["admin"] = admin_username
        return dict(user)

    async def set_owner_in_bulk(self, user_ids: list[int], admin_username: str) -> None:
        if any(user_id not in {user["id"] for user in self.customers} for user_id in user_ids):
            raise PasarGuardError("User not found", 404)
        for user_id in user_ids:
            await self.set_owner_by_id(user_id, admin_username)

    async def delete_admin(self, username: str) -> None:
        if f"delete {username}" in self.refuse:
            raise self.refuse[f"delete {username}"]
        if self.admins.pop(username, None) is None:
            raise PasarGuardError("Admin not found", 404)
        for user in self.customers:
            if user["admin"] == username:
                user["admin"] = None

    def customer(self, user_id: int) -> dict[str, Any]:
        return next(user for user in self.customers if user["id"] == int(user_id))

    def use(self, user_id: int, gb: int) -> None:
        """The customer uses traffic; the admin's own counter grows with it and never shrinks."""
        user = self.customer(user_id)
        user["used_traffic"] += gb * GB
        self.admins[user["admin"]]["used_traffic"] += gb * GB

    async def get_user_by_id(self, user_id: int, **_kwargs: Any) -> dict[str, Any]:
        found = [dict(user) for user in self.customers if user["id"] == int(user_id)]
        if not found:
            raise PasarGuardError("User not found", 404)
        if found[0]["admin"] in self.unreadable:
            raise PasarGuardError("timeout")
        return found[0]

    async def _write_customer(self, user_id: int, values: dict[str, Any]) -> dict[str, Any]:
        """``refuse`` and ``lose_answer`` hold the errors of a customer's writes under ``u<id>``."""
        name = f"u{user_id}"
        if name in self.refuse:
            raise self.refuse[name]
        self.customer(user_id).update(values)
        self.writes.append((name, dict(values)))
        if name in self.lose_answer:
            raise self.lose_answer.pop(name)
        return dict(self.customer(user_id))

    async def modify_user_by_id(self, user_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._write_customer(user_id, payload)

    async def reset_user_by_id(self, user_id: int) -> dict[str, Any]:
        return await self._write_customer(user_id, {"used_traffic": 0, "status": "active"})

    async def set_disabled_by_id(self, user_id: int, disabled: bool) -> dict[str, Any]:
        return await self._write_customer(user_id, {"status": "disabled" if disabled else "active"})

    def gb(self, username: str) -> int:
        return int(self.admins[username]["data_limit"] or 0) // GB

    def users(self, username: str) -> int:
        return int((self.admins[username]["permission_overrides"] or {}).get("max_users") or 0)

    async def get_admin(self, username: str) -> dict[str, Any] | None:
        if username in self.unreadable:
            raise PasarGuardError("timeout")
        admin = self.admins.get(username)
        return dict(admin) if admin else None

    async def get_admin_gate(self, username: str) -> tuple[str, dict[str, Any] | None]:
        if username in self.unreadable:
            return "unreachable", None
        admin = await self.get_admin(username)
        return ("ok", admin) if admin else ("missing", None)

    async def get_admin_role(self, role_id: int) -> dict[str, Any]:
        return dict(self.roles[int(role_id)])

    async def get_admin_roles(self) -> list[dict[str, Any]]:
        return [dict(role) for role in self.roles.values()]

    async def get_admin_roles_with_limits(self) -> list[dict[str, Any]]:
        return await self.get_admin_roles()

    async def get_groups_simple(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": group_id, "name": name} for group_id, name in self.groups.items()]

    def allowed(self, username: str) -> list[int] | None:
        """The groups the panel lets this admin use, read from its role as it is now."""
        role = self.roles[self.admins[username]["role"]["id"]]
        return (role.get("access") or {}).get("allowed_group_ids")

    async def get_admins(self) -> list[dict[str, Any]]:
        return [dict(admin) for admin in self.admins.values()]

    async def get_current_admin(self) -> dict[str, Any]:
        return dict(self.account)

    async def create_admin_role(self, payload: dict[str, Any]) -> dict[str, Any]:
        role = {"id": max(self.roles) + 1, "is_owner": False, "limits": {}, **payload}
        self.roles[role["id"]] = role
        return dict(role)

    async def modify_admin_role(self, role_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        self.roles[int(role_id)].update(payload)
        for admin in self.admins.values():
            if admin["role"]["id"] == int(role_id):
                admin["role"] = dict(self.roles[int(role_id)])
        return dict(self.roles[int(role_id)])

    async def modify_admin(self, username: str, payload: dict[str, Any]) -> dict[str, Any]:
        if username in self.refuse:
            raise self.refuse[username]
        self.writes.append((username, dict(payload)))
        fields = ("data_limit", "permission_overrides", "status", "password")
        self.admins[username].update({key: value for key, value in payload.items() if key in fields})
        if payload.get("role_id"):
            self.admins[username]["role"] = dict(self.roles[int(payload["role_id"])])
        self._measure()
        if username in self.lose_answer:
            raise self.lose_answer.pop(username)
        return dict(self.admins[username])

    async def create_admin(self, payload: dict[str, Any]) -> dict[str, Any]:
        username = str(payload["username"])
        if username in self.refuse:
            raise self.refuse[username]
        if username in self.admins:
            raise PasarGuardError("Admin already exists", 409)
        self.add(username)
        self.admins[username].update({k: v for k, v in payload.items() if k != "role_id"})
        self.admins[username]["role"] = dict(self.roles[int(payload["role_id"])])
        self.highest_family_gb = 0
        self._measure()
        if username in self.lose_answer:
            raise self.lose_answer.pop(username)
        return dict(self.admins[username])

    async def reset_admin_usage(self, username: str) -> dict[str, Any]:
        self.admins[username]["used_traffic"] = 0
        return dict(self.admins[username])
