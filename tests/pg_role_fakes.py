"""Fake PasarGuard accounts for tests that create panel admins.

Creating an admin checks the new role against the creating account's own role
(``app.services.pg_role_ceiling``). Fakes that create admins declare who they are:
the owner, who may hand out any non-owner role, or a Level-1 parent whose role
covers the plain roles these tests pick.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

OWNER_ADMIN: dict[str, Any] = {"username": "owner", "role": {"id": 1, "name": "Owner", "is_owner": True}}
PARENT_ADMIN: dict[str, Any] = {
    "username": "parent",
    "data_limit": None,
    "role": {
        "id": 50,
        "name": "Parent",
        "is_owner": False,
        "permissions": {"users": {"create": True, "read": True}, "admins": {"create": True}},
        "limits": {},
    },
}


def plain_role(role_id: int) -> dict[str, Any]:
    """A full non-owner role with no permissions or limits of its own."""
    return {"id": int(role_id), "name": f"role-{role_id}", "is_owner": False, "permissions": {}, "limits": {}}


async def owner_admin() -> dict[str, Any]:
    return dict(OWNER_ADMIN)


async def parent_admin() -> dict[str, Any]:
    return dict(PARENT_ADMIN)


async def full_plain_role(role_id: int) -> dict[str, Any]:
    return plain_role(role_id)


def as_owner_account(client: Any) -> Any:
    """Make ``client`` answer as the panel owner's account."""
    client.get_current_admin = AsyncMock(side_effect=owner_admin)
    return client


def as_parent_account(client: Any) -> Any:
    """Make ``client`` answer as a Level-1 parent whose role covers every plain role.

    Its full role list mirrors its own ``get_admin_roles``, each non-owner role made plain.
    """

    async def full_roles() -> list[dict[str, Any]]:
        listed = await client.get_admin_roles()
        return [role if role.get("is_owner") else plain_role(role["id"]) for role in listed]

    client.get_current_admin = AsyncMock(side_effect=parent_admin)
    client.get_admin_role = AsyncMock(side_effect=full_plain_role)
    client.get_admin_roles_with_limits = AsyncMock(side_effect=full_roles)
    return client
