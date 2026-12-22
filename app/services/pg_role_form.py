"""PasarGuard roles as a form: what a role may do, its limits, and the change an edit makes.

An edit starts from the role as the panel has it and touches only what the form changed, so settings the form does not
show survive. PasarGuard replaces a whole section (permissions, limits, access) at once; each is sent complete.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.services.numbers import parse_float
from app.services.pg_form_numbers import BYTES_PER_GB, MAX_BYTES
from app.services.pg_role_ceiling import SCOPE_ALL, SCOPE_NONE, permission_level

NAME_MAX = 64
SECONDS_PER_DAY = 86_400
MAX_WHOLE = 2_147_483_647
GRANT_PREFIX = "grant_"

NAME_MSG = "نام نقش را وارد کنید؛ حداکثر ۶۴ نویسه"
GRANT_MSG = "یکی از دسترسی‌ها نامعتبر است"
LIST_MSG = "فهرست گروه‌ها یا تمپلیت‌های مجاز نامعتبر است"

SCOPE_LABELS = ((0, "ندارد"), (1, "مال خودش"), (2, "همه"))


@dataclass(frozen=True, slots=True)
class Grant:
    """One action of a role. A scoped one may cover only the admin's own users or keys."""

    resource: str
    action: str
    label: str
    is_scoped: bool = False

    @property
    def field(self) -> str:
        return f"{GRANT_PREFIX}{self.resource}.{self.action}"


@dataclass(frozen=True, slots=True)
class GrantGroup:
    title: str
    is_risky: bool
    grants: tuple[Grant, ...]


CRUD_LABELS = (
    ("read", "دیدن {}"), ("read_simple", "دیدن فهرست سادهٔ {}"), ("create", "ساخت {}"),
    ("update", "ویرایش {}"), ("delete", "حذف {}"),
)


def _crud(resource: str, noun: str, *, scoped: bool = False) -> tuple[Grant, ...]:
    return tuple(
        Grant(resource, action, label.format(noun), is_scoped=scoped and action != "create")
        for action, label in CRUD_LABELS
    )


GRANT_GROUPS = (
    GrantGroup("کاربران", False, (
        *_crud("users", "کاربر", scoped=True),
        Grant("users", "reset_usage", "ریست مصرف کاربر", True),
        Grant("users", "revoke_sub", "ابطال لینک اشتراک", True),
        Grant("users", "set_owner", "تغییر مالک کاربر", True),
        Grant("users", "activate_next_plan", "فعال کردن پلن بعدی", True),
    )),
    GrantGroup("دستگاه‌ها", False, (
        Grant("hwids", "read", "دیدن دستگاه‌های کاربر"), Grant("hwids", "delete", "حذف دستگاه کاربر"),
    )),
    GrantGroup("گروه‌ها و تمپلیت‌ها", False, (
        *_crud("groups", "گروه"), *_crud("templates", "تمپلیت"), *_crud("client_templates", "قالب کلاینت"),
    )),
    GrantGroup("نودها", False, (
        *_crud("nodes", "نود"), Grant("nodes", "reconnect", "اتصال مجدد نود"),
        Grant("nodes", "stats", "دیدن آمار نود"), Grant("nodes", "logs", "دیدن لاگ نود"),
        Grant("nodes", "update_core", "به‌روزرسانی هستهٔ نود"),
    )),
    GrantGroup("هسته و هاست‌ها", False, (
        *_crud("cores", "هسته"), Grant("hosts", "read", "دیدن هاست"), Grant("hosts", "create", "ساخت هاست"),
        Grant("hosts", "update", "ویرایش و حذف هاست"),
    )),
    GrantGroup("ادمین‌ها و نقش‌ها", True, (
        *_crud("admins", "ادمین"), Grant("admins", "reset_usage", "ریست مصرف ادمین"),
        Grant("admins", "passkeys", "مدیریت کلیدهای ورود (Passkey)"),
        Grant("admin_roles", "read", "دیدن نقش"), Grant("admin_roles", "read_simple", "دیدن فهرست سادهٔ نقش"),
    )),
    GrantGroup("تنظیمات و سیستم", True, (
        Grant("system", "read", "دیدن وضعیت سیستم"), Grant("settings", "read_general", "دیدن تنظیمات عمومی"),
        Grant("settings", "read", "دیدن همهٔ تنظیمات"), Grant("settings", "update", "ویرایش تنظیمات"),
        *_crud("api_keys", "کلید API", scoped=True),
    )),
)


@dataclass(frozen=True, slots=True)
class LimitField:
    """A limit in the unit people type; an empty field is no limit. ``scale`` turns it into the panel's unit."""

    key: str
    label: str
    unit: str
    scale: int = 1

    @property
    def is_whole(self) -> bool:
        return self.scale == 1

    def text(self, limits: Mapping[str, Any]) -> str:
        value = limits.get(self.key)
        if value is None:
            return ""
        return str(int(value)) if self.is_whole else f"{int(value) / self.scale:.4f}".rstrip("0").rstrip(".")

    def read(self, text: str) -> int | None:
        if not text:
            return None
        message = f"«{self.label}» نامعتبر است"
        try:
            value = parse_float(text) * self.scale
        except ValueError:
            raise ValueError(message) from None
        if not 0 <= value <= (MAX_BYTES if self.scale == BYTES_PER_GB else MAX_WHOLE):  # also refuses NaN
            raise ValueError(message)
        if self.is_whole and value != int(value):
            raise ValueError(message)
        return int(value)


LIMIT_ROWS = (
    (LimitField("max_users", "حداکثر تعداد کاربر", "کاربر"),),
    (LimitField("data_limit_min", "کمترین حجم هر کاربر", "گیگ", BYTES_PER_GB),
     LimitField("data_limit_max", "بیشترین حجم هر کاربر", "گیگ", BYTES_PER_GB)),
    (LimitField("expire_min", "کمترین مدت هر کاربر", "روز", SECONDS_PER_DAY),
     LimitField("expire_max", "بیشترین مدت هر کاربر", "روز", SECONDS_PER_DAY)),
    (LimitField("min_hwid_per_user", "کمترین دستگاه هر کاربر", "دستگاه"),
     LimitField("max_hwid_per_user", "بیشترین دستگاه هر کاربر", "دستگاه")),
    (LimitField("on_hold_timeout_min", "کمترین مهلت اولین اتصال", "روز", SECONDS_PER_DAY),
     LimitField("on_hold_timeout_max", "بیشترین مهلت اولین اتصال", "روز", SECONDS_PER_DAY)),
)

# (section or None for the role itself, key, label, help, value of a new role)
SWITCHES = (
    ("access", "require_template", "ساخت کاربر فقط با تمپلیت", "بدون تمپلیت کاربر تازه‌ای ساخته نمی‌شود", False),
    ("features", "can_use_reset_strategy", "ریست دوره‌ای مصرف", "بتواند برای کاربر دورهٔ ریست بگذارد", True),
    ("features", "can_use_next_plan", "پلن بعدی", "بتواند برای کاربر پلن بعدی بگذارد", True),
)
STATUS_SWITCHES = (
    (None, "disabled_when_limited", "بستن کامل پنل پس از پر شدن حجم",
     "خاموش: ادمین فقط می‌بیند و چیزی را تغییر نمی‌دهد", False),
    (None, "disconnect_users_when_limited", "قطع کاربرها پس از پر شدن حجم", "", True),
    (None, "disconnect_users_when_disabled", "قطع کاربرها با غیرفعال شدن ادمین", "", True),
)
ALLOWED_LISTS = (("groups", "allowed_group_ids", "گروه‌های مجاز"), ("templates", "allowed_template_ids", "تمپلیت‌های مجاز"))
SECTION_LABELS = {
    "name": "نام", "permissions": "دسترسی‌ها", "limits": "سقف‌ها", "features": "امکانات", "access": "گروه و تمپلیت",
}


def _section(role: Mapping[str, Any], key: str) -> dict[str, Any]:
    value = role.get(key)
    return dict(value) if isinstance(value, Mapping) else {}


def grant_level(role: Mapping[str, Any], grant: Grant) -> int:
    return permission_level(_section(_section(role, "permissions"), grant.resource).get(grant.action))


def switch_value(role: Mapping[str, Any], section: str | None, key: str, default: bool) -> bool:
    value = (_section(role, section) if section else role).get(key)
    return default if value is None else bool(value)


def allowed_ids(role: Mapping[str, Any], key: str) -> list[int] | None:
    """``None`` allows every one; a list, even an empty one, allows only its members."""
    value = _section(role, "access").get(key)
    return None if value is None else [int(item) for item in value]


def role_stamp(role: Mapping[str, Any]) -> str:
    """Changes when anything about the role changes, to refuse a form opened before that."""
    return hashlib.sha256(json.dumps(role, sort_keys=True, default=str).encode()).hexdigest()[:32]


def _text(form: Mapping[str, Any], key: str) -> str:
    return str(form.get(key) or "").strip()


def _posted_level(form: Mapping[str, Any], grant: Grant) -> int:
    raw = _text(form, grant.field) or "0"
    if raw not in (("0", "1", "2") if grant.is_scoped else ("0", "1")):
        raise ValueError(GRANT_MSG)
    return int(raw) if grant.is_scoped else SCOPE_ALL * int(raw)


def _permissions(form: Mapping[str, Any], role: Mapping[str, Any]) -> dict[str, Any]:
    permissions = _section(role, "permissions")
    for grant in (grant for group in GRANT_GROUPS for grant in group.grants):
        level, current = _posted_level(form, grant), grant_level(role, grant)
        is_same = level == current if grant.is_scoped else bool(level) == bool(current)
        if is_same:
            continue
        actions = _section(permissions, grant.resource)
        actions.pop(grant.action, None)  # A missing action is a denied one.
        if level != SCOPE_NONE:
            actions[grant.action] = {"scope": level} if grant.is_scoped else True
        permissions[grant.resource] = actions
    return permissions


def _limits(form: Mapping[str, Any], role: Mapping[str, Any]) -> dict[str, Any]:
    limits = _section(role, "limits")
    for row in LIMIT_ROWS:
        for limit in row:
            text = _text(form, limit.key)
            if text != limit.text(limits):  # An unchanged one keeps the panel's exact value.
                limits[limit.key] = limit.read(text)
        if len(row) == 2:
            low, high = (limits.get(limit.key) for limit in row)
            if low is not None and high is not None and low > high:
                raise ValueError(f"«{row[0].label}» از «{row[1].label}» بیشتر است")
    return limits


def _posted_ids(form: Mapping[str, Any], noun: str, stored: list[int] | None, known: Mapping[int, str]) -> list[int] | None:
    """The chosen members; ones already allowed that the panel no longer lists stay as they are."""
    choice = _text(form, f"{noun}_choice")
    if choice not in ("all", "only"):
        raise ValueError(LIST_MSG)
    if choice == "all":
        return None
    chosen = {item for item in known if _text(form, f"{noun}_{item}")}
    result = chosen | {item for item in stored or [] if item not in known}
    return stored if stored is not None and result == set(stored) else sorted(result)


def _apply_switches(form: Mapping[str, Any], role: Mapping[str, Any], sections: dict[str, dict[str, Any]]) -> None:
    for section, key, _label, _help, default in (*SWITCHES, *STATUS_SWITCHES):
        is_on = _text(form, key) == "1"
        if is_on != switch_value(role, section, key, default):
            sections[section or ""][key] = is_on


def role_change(
    form: Mapping[str, Any], role: Mapping[str, Any], choices: Mapping[str, Mapping[int, str]]
) -> dict[str, Any]:
    """The body that turns ``role`` into what was posted, empty when nothing changed; ``ValueError`` in Persian."""
    name = _text(form, "name")
    if not name or len(name) > NAME_MAX:
        raise ValueError(NAME_MSG)
    sections: dict[str, dict[str, Any]] = {
        "": {"name": name}, "permissions": _permissions(form, role), "limits": _limits(form, role),
        "features": _section(role, "features"), "access": _section(role, "access"),
    }
    for noun, key, _title in ALLOWED_LISTS:
        stored = allowed_ids(role, key)
        posted = _posted_ids(form, noun, stored, choices[noun])
        if posted != stored:
            sections["access"][key] = posted
    _apply_switches(form, role, sections)
    top = {key: value for key, value in sections.pop("").items() if value != role.get(key)}
    return {**top, **{key: value for key, value in sections.items() if value != _section(role, key)}}


def changes_text(name: str, change: Mapping[str, Any]) -> str:
    """Which parts of the role changed, for the staff log."""
    labels = dict.fromkeys(SECTION_LABELS.get(key, "رفتار با حجم پر یا غیرفعال") for key in change)
    return f"{name}: {'، '.join(labels)}"


def _bounds(limits: Mapping[str, Any], row: tuple[LimitField, ...]) -> str:
    low, high = (limit.text(limits) for limit in row)
    low, unit = low if low != "0" else "", row[0].unit
    if low and high:
        return f"{low} تا {high} {unit}"
    if high:
        return f"تا {high} {unit}"
    return f"از {low} {unit}" if low else "بدون سقف"


def role_row(role: Mapping[str, Any], built_in_ids: frozenset[int]) -> dict[str, Any]:
    """What the list shows of one role."""
    limits = _section(role, "limits")
    max_users = LIMIT_ROWS[0][0].text(limits)
    is_owner = role.get("is_owner") is True
    reach = grant_level(role, GRANT_GROUPS[0].grants[0])
    return {
        "id": int(role["id"]), "name": str(role.get("name") or role["id"]), "is_owner": is_owner,
        "can_delete": not is_owner and int(role["id"]) not in built_in_ids,
        "reach": "همه" if is_owner else dict(SCOPE_LABELS)[reach],
        "users": "بدون سقف" if is_owner or not max_users else f"{max_users} کاربر",
        "volume": "بدون سقف" if is_owner else _bounds(limits, LIMIT_ROWS[1]),
        "period": "بدون سقف" if is_owner else _bounds(limits, LIMIT_ROWS[2]),
    }
