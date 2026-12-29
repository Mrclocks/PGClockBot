"""Is the connected PasarGuard account able to take over the old bot's users?

PasarGuard shows a limited admin only their own users. Checking a migration with such an account would report
nearly every service as missing, and later the shop could not renew what it moved.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.services.pg_role_ceiling import SCOPE_ALL, SCOPE_NONE, RoleCeilingError, load_creator_ceiling, permission_level

UNREADABLE = "نقش حساب پاسارگارد خوانده نشد؛ چند لحظهٔ دیگر دوباره بررسی کنید."
_OWN_USERS = 1
# (resource, action, lowest level, how it is said to the operator)
_ALWAYS = (
    ("users", "read", SCOPE_ALL, "دیدن همهٔ کاربران"),
    ("users", "update", SCOPE_ALL, "ویرایش همهٔ کاربران"),
    ("users", "create", _OWN_USERS, "ساخت کاربر"),
)
_FOR_REPRESENTATIVES = (
    ("users", "set_owner", SCOPE_ALL, "تغییر مالک کاربر"),
    ("admins", "create", _OWN_USERS, "ساخت ادمین"),
)


class PanelAccessError(ValueError):
    """The account cannot do what the move needs; the message is safe to show."""


def _missing(permissions: Mapping[str, Any], *, has_representatives: bool) -> list[str]:
    needed = _ALWAYS + (_FOR_REPRESENTATIVES if has_representatives else ())
    missing = []
    for resource, action, level, title in needed:
        grants = permissions.get(resource)
        granted = permission_level(grants.get(action)) if isinstance(grants, Mapping) else SCOPE_NONE
        if granted < level:
            missing.append(title)
    return missing


async def check_panel_access(pg: Any, *, has_representatives: bool) -> None:
    try:
        account = await load_creator_ceiling(pg)
    except RoleCeilingError as exc:
        raise PanelAccessError(UNREADABLE) from exc
    if account.is_owner:
        return
    if missing := _missing(account.permissions, has_representatives=has_representatives):
        raise PanelAccessError(
            f"حساب پاسارگارد این دسترسی‌ها را ندارد: {'، '.join(missing)}. با حساب مالک پاسارگارد وصل شوید و دوباره بررسی کنید."
        )
