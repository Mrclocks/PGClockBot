"""Which PasarGuard role is safe for a representative, and what makes the others risky.

A representative logs in to PasarGuard with its own admin, so whatever its role allows it can do
there without this bot: read or change other representatives' users, create admins, change roles or
settings. A safe role reaches only the admin's own users, and PasarGuard must disconnect those users
when the admin's volume is used up. PasarGuard's rules apply: a grant is ``True`` (everything) or
``{"scope": 1}`` (own users) / ``{"scope": 2}`` (everything).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.services.pg_role_ceiling import SCOPE_NONE, permission_level

OWN_USERS = 1
SAFE_ROLE_NAME = "نماینده"

# User actions PasarGuard limits to the admin's own users; ``create`` has no such limit.
_OWN_USER_ACTIONS = ("read", "read_simple", "update", "delete", "reset_usage", "revoke_sub", "activate_next_plan")
_LIMIT_FLAG = "disconnect_users_when_limited"

RISK_OWNER = "نقش مالک پاسارگارد است"
RISK_ADMINS = "به ادمین‌های پاسارگارد دسترسی دارد"
RISK_ROLES = "می‌تواند نقش‌ها را تغییر دهد"
RISK_ALL_USERS = "کاربران نماینده‌های دیگر را هم می‌بیند یا تغییر می‌دهد"
RISK_PANEL = "می‌تواند تنظیمات، نودها، گروه‌ها یا قالب‌های پاسارگارد را تغییر دهد"
RISK_KEEPS_CONNECTED = "کاربرانش بعد از تمام‌شدن حجم نماینده قطع نمی‌شوند"

_PANEL_SECTIONS = ("nodes", "groups", "hosts", "templates", "client_templates", "cores", "settings")
_WRITE_ACTIONS = ("create", "update", "delete", "reconnect", "update_core")


def _grants(role: Mapping[str, Any], section: str) -> Mapping[str, Any]:
    permissions = role.get("permissions")
    grants = permissions.get(section) if isinstance(permissions, Mapping) else None
    return grants if isinstance(grants, Mapping) else {}


def _any_grant(role: Mapping[str, Any], section: str, actions: tuple[str, ...] | None = None) -> bool:
    grants = _grants(role, section)
    return any(permission_level(grants.get(action)) > SCOPE_NONE for action in (actions or tuple(grants)))


def _reaches_other_users(role: Mapping[str, Any]) -> bool:
    users = _grants(role, "users")
    return permission_level(users.get("set_owner")) > SCOPE_NONE or any(
        permission_level(users.get(action)) > OWN_USERS for action in _OWN_USER_ACTIONS
    )


def role_risks(role: Mapping[str, Any]) -> list[str]:
    """Why this full role is not safe for a representative, in Persian; empty when it is."""
    if role.get("is_owner") is True:
        return [RISK_OWNER]
    checks = (
        (_any_grant(role, "admins"), RISK_ADMINS),
        (_any_grant(role, "admin_roles", _WRITE_ACTIONS), RISK_ROLES),
        (_reaches_other_users(role), RISK_ALL_USERS),
        (any(_any_grant(role, section, _WRITE_ACTIONS) for section in _PANEL_SECTIONS), RISK_PANEL),
        # Older panels do not send the flag; they always disconnect.
        (role.get(_LIMIT_FLAG) is False, RISK_KEEPS_CONNECTED),
    )
    return [label for risky, label in checks if risky]


def _own_users_grants(users: Mapping[str, Any]) -> dict[str, Any]:
    """The same user actions, limited to the admin's own users."""
    grants = {
        action: {"scope": OWN_USERS} if action in _OWN_USER_ACTIONS and permission_level(value) > OWN_USERS else value
        for action, value in users.items()
    }
    if "set_owner" in grants:
        grants["set_owner"] = None
    return grants


def _without_writes(grants: Mapping[str, Any]) -> dict[str, Any]:
    return {action: None if action in _WRITE_ACTIONS else value for action, value in grants.items()}


def safe_role_change(role: Mapping[str, Any]) -> dict[str, Any]:
    """The smallest change that makes an existing role safe; empty when it already is.

    PasarGuard replaces ``permissions`` as a whole, so everything harmless is sent back unchanged.
    """
    if not role_risks(role):
        return {}
    stored = role.get("permissions")
    permissions = dict(stored) if isinstance(stored, Mapping) else {}
    permissions.pop("admins", None)
    for section in ("admin_roles", *_PANEL_SECTIONS):
        if isinstance(permissions.get(section), Mapping):
            permissions[section] = _without_writes(permissions[section])
    if isinstance(permissions.get("users"), Mapping):
        permissions["users"] = _own_users_grants(permissions["users"])
    change: dict[str, Any] = {}
    if permissions != stored:
        change["permissions"] = permissions
    if role.get(_LIMIT_FLAG) is False:
        change[_LIMIT_FLAG] = True
    return change


def safe_role() -> dict[str, Any]:
    """The ready-made representative role: everything on its own users, reading what a sale needs."""
    own = {"scope": OWN_USERS}
    return {
        "name": SAFE_ROLE_NAME,
        "permissions": {
            "users": {"create": True, **dict.fromkeys(_OWN_USER_ACTIONS, own)},
            "groups": {"read_simple": True},
            "templates": {"read": True, "read_simple": True},
            "system": {"read": True},
            "settings": {"read_general": True},
            "hwids": {"read": True, "delete": True},
        },
        _LIMIT_FLAG: True,
    }
