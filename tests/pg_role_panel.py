"""A fake PasarGuard with admin roles, following its rules: owner role locked, a used role is not deleted."""

from __future__ import annotations

from typing import Any

from app.services.pasarguard import PasarGuardError
from tests.pg_platform_account import OWNER_ROLE
from tests.test_pg_write_routes_authz import RecordingPanel

GB = 1024**3
SHOP_ROLE: dict[str, Any] = {
    "id": 5, "name": "نماینده", "is_owner": False, "created_at": "2026-01-01T00:00:00Z",
    "permissions": {
        "users": {"create": True, "read": {"scope": 1}, "update": {"scope": 1}, "delete": {"scope": 0}},
        "groups": {"read_simple": True, "update": {"scope": 2}},
        "admin_roles": {"create": True}, "future": {"fly": True},
    },
    "limits": {"max_users": 0, "data_limit_min": 1, "data_limit_max": 50 * GB, "expire_min": None,
               "expire_max": 90 * 86_400, "future_max": 7},
    "features": {"can_use_reset_strategy": True, "can_use_next_plan": False},
    "access": {"require_template": False, "allowed_template_ids": None, "allowed_group_ids": [2, 99]},
    "hwid": {"mode": "override", "forced": True},
    "disabled_when_limited": False, "disconnect_users_when_limited": True, "disconnect_users_when_disabled": True,
}


class RoleAdminPanel(RecordingPanel):
    def __init__(self, account_role: dict[str, Any] | None = None) -> None:
        super().__init__()
        self.account_role = account_role or OWNER_ROLE
        self.roles = {1: OWNER_ROLE, 3: {**SHOP_ROLE, "id": 3, "name": "operator"}, 5: SHOP_ROLE}
        self.used = {3}
        self.writes: list[tuple[Any, ...]] = []

    async def get_current_admin(self) -> dict[str, Any]:
        return {"id": 1, "username": "root", "role": self.account_role}

    async def get_admin_roles_with_limits(self) -> list[dict[str, Any]]:
        return list(self.roles.values())

    async def get_admin_role(self, role_id: int) -> dict[str, Any]:
        if role_id not in self.roles:
            raise PasarGuardError("GET failed (404)", 404, '{"detail": "Role not found"}')
        return self.roles[role_id]

    async def get_groups_simple(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": 1, "name": "یک"}, {"id": 2, "name": "<b>دو</b>"}]

    async def get_user_templates_simple(self) -> list[dict[str, Any]]:
        return [{"id": 4, "name": "ماهانه"}]

    def _assert_free(self, name: str, role_id: int | None = None) -> None:
        if any(role["name"] == name and key != role_id for key, role in self.roles.items()):
            raise PasarGuardError("failed (409)", 409, '{"detail": "Role with this name already exists"}')

    async def create_admin_role(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._assert_free(payload["name"])
        self.writes.append(("create", payload))
        return {"id": 9, **payload}

    async def modify_admin_role(self, role_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        self._assert_free(payload.get("name", ""), role_id)
        self.writes.append(("edit", role_id, payload))
        self.roles[role_id] = {**self.roles[role_id], **payload}
        return self.roles[role_id]

    async def delete_admin_role(self, role_id: int) -> None:
        if role_id in self.used:
            raise PasarGuardError("DELETE failed (409)", 409, '{"detail": "1 admin(s) are assigned to it"}')
        self.writes.append(("delete", role_id))
        del self.roles[role_id]
