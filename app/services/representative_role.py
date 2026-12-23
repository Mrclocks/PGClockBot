"""The PasarGuard roles this bot makes for representatives: the ready-made one and safe copies.

Both are looked up by content first, so repeating a creation, or losing its answer, never piles up
roles; the names are only labels.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import httpx

from app.services.pasarguard import PasarGuardError
from app.services.pg_role_admin import RoleRefused, assert_live_owner
from app.services.pg_role_safety import SAFE_ROLE_NAME, role_risks, safe_role, safe_role_change

logger = logging.getLogger(__name__)

# Everything of a role that a safe copy keeps; permissions are made safe first.
_COPIED = ("permissions", "limits", "features", "access", "hwid", "disabled_when_limited", "disconnect_users_when_disabled")
_COPIES = 100
# Names of the roles that are limited to some groups; they are never taken for the ready-made role.
_GROUP_PREFIX = f"{SAFE_ROLE_NAME} · "
# PasarGuard takes 64 characters; the rest is for the number of a second role with the same name.
_LABEL_MAX = 58
_LIMIT_FLAG = "disconnect_users_when_limited"

# What a package form sends for the ready-made role, which is stored as «no role chosen».
READY = "ready"

NO_NAME = "نامی برای نقش تازه پیدا نشد؛ یکی از نقش‌های قدیمی «نماینده» را حذف کنید"


def _pruned(value: Any) -> Any:
    """Without empty grants: the panel lists every action, a role made here only the granted ones."""
    if isinstance(value, list):
        return sorted(value, key=str)
    if not isinstance(value, Mapping):
        return value
    kept = {key: _pruned(item) for key, item in value.items()}
    return {key: item for key, item in kept.items() if item not in (None, False, {})}


def _safe_copy(role: Mapping[str, Any]) -> dict[str, Any]:
    changed = {**role, **safe_role_change(role)}
    return {_LIMIT_FLAG: True, **{key: changed[key] for key in _COPIED if changed.get(key) is not None}}


def _is_like(role: Mapping[str, Any], wanted: Mapping[str, Any]) -> bool:
    # A panel that does not know the flag always disconnects, which is what is wanted.
    known = {key: value for key, value in wanted.items() if key != _LIMIT_FLAG or key in role}
    return all((_pruned(role.get(key)) or None) == (_pruned(value) or None) for key, value in known.items())


def _made_here(role: Mapping[str, Any], *, limited_too: bool) -> bool:
    name = str(role.get("name") or "")
    return name.startswith(SAFE_ROLE_NAME) and (limited_too or not name.startswith(_GROUP_PREFIX))


async def _role_like(client: Any, wanted: Mapping[str, Any], *, label: str = SAFE_ROLE_NAME) -> int:
    """The id of a role exactly like ``wanted``: an earlier copy when there is one, else a new one."""
    roles = await client.get_admin_roles_with_limits()
    # ``wanted`` without ``access`` says nothing about groups, so a role limited to some never answers it.
    for role in roles:
        if _made_here(role, limited_too="access" in wanted) and _is_like(role, wanted):
            return int(role["id"])
    taken = {str(role.get("name") or "") for role in roles}
    names = [label, *(f"{label} {number}" for number in range(2, _COPIES))]
    name = next((candidate for candidate in names if candidate not in taken), None)
    if name is None:
        raise RoleRefused(NO_NAME)
    created = await client.create_admin_role({**wanted, "name": name})
    return int(created["id"])


async def safe_copy_of(client: Any, role: Mapping[str, Any]) -> int:
    """The id of a role like this one without its risky rights; made when the panel has none."""
    return await _role_like(client, _safe_copy(role))


def allowed_groups(role: Mapping[str, Any]) -> list[int] | None:
    """The groups a role is limited to; None when it reaches every group."""
    access = role.get("access")
    allowed = access.get("allowed_group_ids") if isinstance(access, Mapping) else None
    return [int(group_id) for group_id in allowed] if isinstance(allowed, list) else None


async def role_with_groups(client: Any, role: Mapping[str, Any], group_ids: list[int] | None, names: Mapping[int, str]) -> int:
    """The id of a safe role like this one that reaches only ``group_ids`` (None: every group)."""
    stored = role.get("access")
    access = {**(stored if isinstance(stored, Mapping) else {}), "allowed_group_ids": group_ids and sorted(group_ids)}
    wanted = _safe_copy({**role, "access": access})
    if _is_like(role, wanted):
        return int(role["id"])
    label = SAFE_ROLE_NAME
    if group_ids is not None:
        label = (_GROUP_PREFIX + "، ".join(names.get(gid) or str(gid) for gid in sorted(group_ids)))[:_LABEL_MAX].strip()
    return await _role_like(client, wanted, label=label)


async def ready_role_id(client: Any) -> int:
    """The id of the ready-made representative role; made when the panel does not have it."""
    return await _role_like(client, {key: value for key, value in safe_role().items() if key != "name"})


def role_from_form(raw: Any, current: int | None) -> int | None:
    """The role a package form chose; an unreadable role list posts nothing and keeps the current one."""
    value = str(raw or "").strip()
    if value == READY:
        return None
    return int(value) if value.isdigit() and int(value) > 0 else current


async def default_role_id(client: Any) -> int | None:
    """The role of a new representative nobody chose one for: a safe one the panel already has alone, else the ready-made one.

    None when the panel has no roles or does not let the bot make one; the caller then falls back
    to what the panel itself offers.
    """
    try:
        roles = await client.get_admin_roles_with_limits()
        if not roles:
            return None
        others = [
            role for role in roles
            if role.get("is_owner") is not True and not str(role.get("name") or "").startswith(_GROUP_PREFIX)
        ]
        if len(others) == 1 and "permissions" in others[0] and not role_risks(others[0]):
            return int(others[0]["id"])
        return await ready_role_id(client)
    except (RoleRefused, PasarGuardError, httpx.HTTPError, OSError):
        logger.warning("ready-made representative role is not available", exc_info=True)
        return None


async def add_safe_role(client: Any) -> None:
    """The owner's «add the ready-made role» button."""
    await assert_live_owner(client)
    await ready_role_id(client)
