"""Keep a new PasarGuard admin within the reach of the account that creates it.

PasarGuard lets any admin with ``admins.create`` give a new admin any non-owner
role, including one that can do more than the creator. Every path in PGClockBot
that creates a panel admin checks the chosen role here first, against the live
role of the panel account the request runs as. The comparison follows
PasarGuard's own rules: an action's scope (``True`` = all, ``{"scope": 1}`` = own
users), ``None`` limits mean "no limit", and per-admin ``permission_overrides``
win over the role's limits.

The owner role has no ceiling. A creator whose role cannot be read is refused:
granting a role nobody could compare would reopen the same gap.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

logger = logging.getLogger(__name__)

ROLE_ABOVE_CREATOR = (
    "این نقش پاسارگارد دسترسی یا سقفی بیشتر از حساب سازنده دارد؛ "
    "فقط نقشی را می‌توان داد که از نقش خود شما بالاتر نباشد."
)
LIMIT_ABOVE_CREATOR = "سقف‌های واردشده برای ادمین جدید از سقف‌های حساب سازنده بیشتر است."
TRAFFIC_ABOVE_CREATOR = "سقف حجم ادمین جدید نمی‌تواند از سقف حجم حساب سازنده بیشتر یا نامحدود باشد."
CREATOR_ROLE_UNREADABLE = (
    "نقش حساب سازنده در پاسارگارد خوانده نشد، پس نمی‌توان مطمئن شد نقش انتخابی بالاتر از آن نیست. "
    "چند لحظه بعد دوباره تلاش کنید."
)
TARGET_ROLE_UNREADABLE = (
    "جزئیات نقش انتخابی در پاسارگارد خوانده نشد، پس نمی‌توان آن را با نقش سازنده مقایسه کرد. "
    "چند لحظه بعد دوباره تلاش کنید."
)

# PasarGuard's PermissionScope: missing or malformed grants are denied.
SCOPE_NONE = 0
SCOPE_ALL = 2
# RoleLimits fields that cap from above and from below; ``None`` means no limit.
UPPER_LIMIT_KEYS = ("max_users", "data_limit_max", "expire_max", "max_hwid_per_user", "on_hold_timeout_max")
LOWER_LIMIT_KEYS = ("data_limit_min", "expire_min", "min_hwid_per_user", "on_hold_timeout_min")
ACCESS_ID_KEYS = ("allowed_template_ids", "allowed_group_ids")
FEATURE_KEYS = ("can_use_reset_strategy", "can_use_next_plan")


class RoleCeilingError(ValueError):
    """The new admin would get more than the creator has, or the comparison could not be made."""


class _CreatorSource(Protocol):
    async def get_current_admin(self) -> dict | None: ...


class _RoleReader(Protocol):
    async def get_admin_role(self, role_id: int) -> dict: ...


@dataclass(frozen=True, slots=True)
class CreatorCeiling:
    """What the creating account may hand on: its role as PasarGuard applies it to itself."""

    is_owner: bool
    username: str | None = None
    permissions: Mapping[str, Any] = field(default_factory=dict)
    limits: Mapping[str, Any] = field(default_factory=dict)
    access: Mapping[str, Any] = field(default_factory=dict)
    features: Mapping[str, Any] = field(default_factory=dict)
    data_limit: int | None = None


def _as_mapping(value: Any) -> Mapping[str, Any]:
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    return value if isinstance(value, Mapping) else {}


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def permission_level(value: Any) -> int:
    """PasarGuard's access level of one action grant (0 none, 1 own users, 2 all)."""
    if value is True:
        return SCOPE_ALL
    if isinstance(value, Mapping) and set(value) == {"scope"}:
        scope = _int_or_none(value.get("scope"))
        if scope is not None and SCOPE_NONE <= scope <= SCOPE_ALL:
            return scope
    return SCOPE_NONE


def effective_limits(limits: Any, overrides: Any = None) -> dict[str, Any]:
    """Role limits with the admin's non-null ``permission_overrides`` on top, as PasarGuard merges them."""
    set_overrides = {key: value for key, value in _as_mapping(overrides).items() if value is not None}
    return {**_as_mapping(limits), **set_overrides}


def ceiling_from_admin(
    admin: Mapping[str, Any] | None, role: Mapping[str, Any] | None = None
) -> CreatorCeiling | None:
    """The ceiling of an admin as ``GET /api/admin`` returns it, or ``None`` without a readable role.

    ``role`` replaces the nested role when the panel sent only its id.
    """
    if not isinstance(admin, Mapping):
        return None
    role = _as_mapping(role) or _as_mapping(admin.get("role"))
    username = str(admin.get("username") or "").strip() or None
    if role.get("is_owner") is True:
        return CreatorCeiling(is_owner=True, username=username)
    if not role and admin.get("is_sudo") is True:
        # PasarGuard before roles: its sudo flag was the owner.
        return CreatorCeiling(is_owner=True, username=username)
    if "permissions" not in role:
        return None
    return CreatorCeiling(
        is_owner=False,
        username=username,
        permissions=_as_mapping(role.get("permissions")),
        limits=effective_limits(role.get("limits"), admin.get("permission_overrides")),
        access=_as_mapping(role.get("access")),
        features=_as_mapping(role.get("features")),
        data_limit=_int_or_none(admin.get("data_limit")),
    )


def _role_id_of(admin: Mapping[str, Any]) -> int | None:
    rid = _int_or_none(_as_mapping(admin.get("role")).get("id"))
    return rid if rid is not None else _int_or_none(admin.get("role_id"))


async def load_creator_ceiling(
    creator: _CreatorSource, *, role_reader: _RoleReader | None = None
) -> CreatorCeiling:
    """Live ceiling of the panel account behind ``creator``; refuses when it cannot be read."""
    try:
        admin = await creator.get_current_admin()
    except Exception as exc:
        logger.warning("PasarGuard creator account unreadable for a role check", exc_info=True)
        raise RoleCeilingError(CREATOR_ROLE_UNREADABLE) from exc
    ceiling = ceiling_from_admin(admin)
    if ceiling is None and isinstance(admin, Mapping) and (rid := _role_id_of(admin)) is not None:
        # The panel named the role without its permissions: read the full role instead.
        try:
            role = await _read_full_role(rid, _readers(creator, role_reader))
        except RoleCeilingError as exc:
            raise RoleCeilingError(CREATOR_ROLE_UNREADABLE) from exc
        ceiling = ceiling_from_admin(admin, role)
    if ceiling is None:
        raise RoleCeilingError(CREATOR_ROLE_UNREADABLE)
    return ceiling


def _readers(creator: Any, role_reader: Any | None) -> list[Any]:
    return [creator] + ([role_reader] if role_reader is not None and role_reader is not creator else [])


def _permission_excess(ceiling: Mapping[str, Any], requested: Mapping[str, Any]) -> list[str]:
    excess: list[str] = []
    for resource, actions in requested.items():
        allowed = _as_mapping(ceiling.get(resource))
        for action, value in _as_mapping(actions).items():
            if permission_level(value) > permission_level(allowed.get(action)):
                excess.append(f"{resource}.{action}")
    return excess


def _limit_excess(ceiling: Mapping[str, Any], requested: Mapping[str, Any]) -> list[str]:
    excess: list[str] = []
    for key in UPPER_LIMIT_KEYS:
        cap, wanted = _int_or_none(ceiling.get(key)), _int_or_none(requested.get(key))
        if cap is not None and (wanted is None or wanted > cap):
            excess.append(f"limits.{key}")
    for key in LOWER_LIMIT_KEYS:
        floor, wanted = _int_or_none(ceiling.get(key)), _int_or_none(requested.get(key))
        if floor is not None and (wanted is None or wanted < floor):
            excess.append(f"limits.{key}")
    return excess


def _id_set(value: Any) -> set[int] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return None
    ids = {_int_or_none(item) for item in value}
    return {item for item in ids if item is not None}


def _access_excess(ceiling: Mapping[str, Any], requested: Mapping[str, Any]) -> list[str]:
    excess: list[str] = []
    if ceiling.get("require_template") is True and requested.get("require_template") is not True:
        excess.append("access.require_template")
    for key in ACCESS_ID_KEYS:
        allowed = _id_set(ceiling.get(key))
        if allowed is None:
            continue
        wanted = _id_set(requested.get(key))
        # An empty list may mean "no restriction" to PasarGuard, as None does, so it never fits a limit.
        if not wanted or not wanted <= allowed:
            excess.append(f"access.{key}")
    return excess


def _feature_excess(ceiling: Mapping[str, Any], requested: Mapping[str, Any]) -> list[str]:
    # PasarGuard defaults both features to on, so only an explicit ``False`` restricts.
    return [
        f"features.{key}"
        for key in FEATURE_KEYS
        if ceiling.get(key) is False and requested.get(key) is not False
    ]


def role_excess(
    ceiling: CreatorCeiling, role: Mapping[str, Any], *, overrides: Mapping[str, Any] | None = None
) -> list[str]:
    """What ``role`` (with ``overrides``) grants beyond ``ceiling``; empty when it fits."""
    if ceiling.is_owner:
        return []
    if role.get("is_owner") is True:
        return ["is_owner"]
    return [
        *_permission_excess(ceiling.permissions, _as_mapping(role.get("permissions"))),
        *_limit_excess(ceiling.limits, effective_limits(role.get("limits"), overrides)),
        *_access_excess(ceiling.access, _as_mapping(role.get("access"))),
        *_feature_excess(ceiling.features, _as_mapping(role.get("features"))),
    ]


def capped_data_limit(ceiling: CreatorCeiling, requested: int | None) -> int | None:
    """The new admin's total traffic cap: never unlimited or above a limited creator's own cap."""
    if ceiling.is_owner or ceiling.data_limit is None:
        return requested
    if requested is None or requested <= 0:
        return ceiling.data_limit
    return min(int(requested), ceiling.data_limit)


def assert_data_limit_within(ceiling: CreatorCeiling, requested: int | None) -> None:
    """Refuse an explicit traffic cap that a limited creator could not have itself."""
    if ceiling.is_owner or ceiling.data_limit is None:
        return
    if requested is None or requested <= 0 or requested > ceiling.data_limit:
        raise RoleCeilingError(TRAFFIC_ABOVE_CREATOR)


def new_admin_data_limit(ceiling: CreatorCeiling, requested: int | None) -> int | None:
    """The traffic cap to create an admin with: an explicit cap must fit, an empty one becomes the creator's own."""
    if requested is not None and requested > 0:
        assert_data_limit_within(ceiling, requested)
        return int(requested)
    return capped_data_limit(ceiling, None)


async def _read_full_role(role_id: int, readers: Sequence[_RoleReader]) -> Mapping[str, Any]:
    for reader in readers:
        try:
            role = await reader.get_admin_role(int(role_id))
        except Exception:
            # A limited creator often lacks ``admin_roles.read``; the next reader may have it.
            logger.debug("PasarGuard role %s unreadable through one client", role_id, exc_info=True)
            continue
        role = _as_mapping(role)
        if "permissions" in role:
            return role
    raise RoleCeilingError(TARGET_ROLE_UNREADABLE)


async def assert_role_within_creator(
    creator: Any,
    role_id: int,
    *,
    role_reader: _RoleReader | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> CreatorCeiling:
    """Refuse ``role_id`` when it reaches beyond the account behind ``creator``.

    ``role_reader`` is a second client allowed to read full roles, for a creator whose
    own role may not read them. Returns the creator's ceiling for further checks.
    """
    ceiling = await load_creator_ceiling(creator, role_reader=role_reader)
    if ceiling.is_owner:
        return ceiling
    role = await _read_full_role(role_id, _readers(creator, role_reader))
    excess = role_excess(ceiling, role, overrides=overrides)
    if not excess:
        return ceiling
    logger.info("refused PasarGuard role id=%s above its creator: %s", role_id, ", ".join(excess[:10]))
    role_alone_fits = not role_excess(ceiling, role)
    raise RoleCeilingError(LIMIT_ABOVE_CREATOR if role_alone_fits else ROLE_ABOVE_CREATOR)


async def roles_within_creator(
    creator: Any, roles: Sequence[Mapping[str, Any]], *, role_reader: Any | None = None
) -> list[Mapping[str, Any]]:
    """The subset of ``roles`` the account behind ``creator`` may hand on, for a role picker.

    The picker only narrows the choice; the create path checks the role again. When the
    creator or the full roles cannot be read, nothing is offered.
    """
    try:
        ceiling = await load_creator_ceiling(creator, role_reader=role_reader)
    except RoleCeilingError:
        return []
    if ceiling.is_owner:
        return list(roles)
    full = await _full_roles_by_id(creator, role_reader)
    out: list[Mapping[str, Any]] = []
    for role in roles:
        rid = _int_or_none(role.get("id"))
        detail = full.get(rid) if rid is not None else None
        if detail is not None and not role_excess(ceiling, detail):
            out.append(role)
    return out


async def _full_roles_by_id(creator: Any, role_reader: Any | None) -> dict[int, Mapping[str, Any]]:
    for reader in _readers(creator, role_reader):
        try:
            roles = await reader.get_admin_roles_with_limits()
        except Exception:
            logger.debug("full PasarGuard role list unreadable through one client", exc_info=True)
            continue
        by_id = {
            rid: role
            for role in (roles if isinstance(roles, list) else [])
            if isinstance(role, Mapping) and "permissions" in role and (rid := _int_or_none(role.get("id"))) is not None
        }
        if by_id:
            return by_id
    return {}
