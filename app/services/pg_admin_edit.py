"""Editing a PasarGuard admin from the «ادمین‌ها» page: role, traffic cap, status, note, password and usage reset.

The page acts through the bot's own panel account, so every change is checked against the live
role of that account: the right to edit admins, the admins it may act on, and a ceiling on the
role and cap it hands on (see ``pg_role_ceiling``). An admin that belongs to a shop is not edited
here: its role and capacity come from the shop's plan and would be overwritten.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import OrgPrincipal
from app.services.credential_policy import validate_credentials
from app.services.numbers import parse_float
from app.services.pg_admin_roles import resolve_new_admin_role
from app.services.pg_admin_subscription import STATUS_EXPIRED, get_subscription
from app.services.pg_admin_visibility import ADMIN_OUT_OF_SCOPE, AdminScope, admin_in_scope
from app.services.pg_read_cache import invalidate_capability_cache
from app.services.pg_role_ceiling import (
    CreatorCeiling,
    RoleCeilingError,
    assert_data_limit_within,
    assert_role_within_creator,
    load_creator_ceiling,
    permission_level,
)
from app.services.pg_staff_access import access_by_pg_username, resolve_existing_web_access
from app.services.representative_role_follow import follow_family_now

BYTES_PER_GB = 1024**3
MAX_BYTES = 2**63 - 1
NOTE_MAX = 500
DISABLED = "disabled"

NOT_ALLOWED = "حساب پاسارگاردی که پنل با آن وصل است اجازهٔ این کار روی ادمین‌ها را ندارد؛ چیزی تغییر نکرد."
NOT_FOUND = "این ادمین در پاسارگارد پیدا نشد؛ فهرست را تازه کنید."
OWNER_LOCKED = "ادمین مالک پاسارگارد فقط از خود پاسارگارد ویرایش می‌شود."
SELF_LOCKED = "این حسابی است که پنل با آن به پاسارگارد وصل است؛ ویرایشش اتصال پنل را قطع می‌کند."
SHOP_LOCKED = "این ادمین نماینده است؛ نقش، حجم و وضعیتش از صفحهٔ نماینده تعیین می‌شود."
ABOVE_ACCOUNT = "دسترسی این ادمین از حساب متصل پنل بیشتر است و نمی‌توانید آن را ویرایش کنید."
PASSWORD_ELSEWHERE = "رمز این ادمین همان رمز ورودش به وب‌پنل است؛ از «ویرایش دسترسی ادمین فرعی» عوض می‌شود."
SUBSCRIPTION_EXPIRED = "اشتراک زمانی این ادمین تمام شده است؛ برای فعال شدن، اشتراکش را تمدید کنید."
BAD_DATA_LIMIT = "سقف حجم ادمین نامعتبر است"
BAD_ROLE = "نقش انتخاب‌شده نامعتبر است"
NOTE_TOO_LONG = "یادداشت نمی‌تواند از ۵۰۰ نویسه بیشتر باشد"

FIELD_LABELS = {
    "role_id": "نقش",
    "data_limit": "سقف حجم",
    "status": "وضعیت",
    "password": "رمز",
    "note": "یادداشت",
}


class AdminEditRefused(ValueError):
    """The change is not allowed; the message is safe to show staff."""


@dataclass(frozen=True, slots=True)
class EditableAdmin:
    """One admin this account may edit, with what the form shows and what the save compares against."""

    username: str
    raw: Mapping[str, Any]
    ceiling: CreatorCeiling
    can_update: bool
    can_reset: bool
    password_editable: bool

    @property
    def admin_id(self) -> int | None:
        value = self.raw.get("id")
        return int(value) if value is not None else None

    @property
    def role_id(self) -> int | None:
        role = self.raw.get("role")
        value = role.get("id") if isinstance(role, Mapping) else self.raw.get("role_id")
        return int(value) if value is not None else None

    @property
    def is_enabled(self) -> bool:
        return str(self.raw.get("status") or "active").lower() != DISABLED

    @property
    def data_limit_text(self) -> str:
        """The cap in gigabytes as the form shows it; «۰» is unlimited."""
        limit = int(self.raw.get("data_limit") or 0)
        return f"{limit / BYTES_PER_GB:.2f}".rstrip("0").rstrip(".") if limit > 0 else "0"

    @property
    def note(self) -> str:
        return str(self.raw.get("note") or "")


@dataclass(frozen=True, slots=True)
class AdminEditForm:
    """The posted fields, as typed."""

    role_raw: str
    data_limit_gb: str
    enabled: bool
    password: str
    note: str


@dataclass(frozen=True, slots=True)
class SavedAdminEdit:
    """What a save changed, in words for the staff log."""

    admin_id: int | None
    changed: tuple[str, ...]


def _may(ceiling: CreatorCeiling, action: str) -> bool:
    if ceiling.is_owner:
        return True
    admins = ceiling.permissions.get("admins")
    return isinstance(admins, Mapping) and permission_level(admins.get(action)) > 0


def _norm(username: Any) -> str:
    return str(username or "").strip().lower()


async def _uses_password_here(session: AsyncSession, name: str, source: str) -> bool:
    """The admin signs in here with this password, so a change in PasarGuard alone would lock it out."""
    if source != "none":
        return True
    stored = select(OrgPrincipal.id).where(
        func.lower(OrgPrincipal.pg_username) == name, OrgPrincipal.pg_password_enc.is_not(None)
    )
    return await session.scalar(stored.limit(1)) is not None


async def _assert_not_above(client: Any, admin: Mapping[str, Any], ceiling: CreatorCeiling) -> None:
    role = admin.get("role") if isinstance(admin.get("role"), Mapping) else {}
    if role.get("is_owner") is True or admin.get("is_owner") is True:
        raise AdminEditRefused(OWNER_LOCKED)
    role_id = role.get("id") or admin.get("role_id")
    if ceiling.is_owner or role_id is None:
        return
    overrides = admin.get("permission_overrides")
    try:
        await assert_role_within_creator(
            client, int(role_id), overrides=overrides if isinstance(overrides, Mapping) else None
        )
    except RoleCeilingError as exc:
        raise AdminEditRefused(ABOVE_ACCOUNT) from exc


async def load_editable_admin(session: AsyncSession, client: Any, username: str) -> EditableAdmin:
    """The admin with its live state; ``ValueError`` with a safe message when this account may not edit it."""
    ceiling = await load_creator_ceiling(client)
    can_update, can_reset = _may(ceiling, "update"), _may(ceiling, "reset_usage")
    if not (can_update or can_reset):
        raise AdminEditRefused(NOT_ALLOWED)
    name = _norm(username)
    scope = AdminScope(sees_every_admin=ceiling.is_owner, viewer_username=ceiling.username)
    if not await admin_in_scope(session, scope, name):
        raise AdminEditRefused(ADMIN_OUT_OF_SCOPE)
    access = await resolve_existing_web_access(session, name)
    if access.source == "owner" or name == _norm(ceiling.username):
        raise AdminEditRefused(SELF_LOCKED)
    if access.source == "reseller":
        raise AdminEditRefused(SHOP_LOCKED)
    admin = await client.get_admin(str(username).strip())
    if not isinstance(admin, Mapping) or _norm(admin.get("username")) != name:
        raise AdminEditRefused(NOT_FOUND)
    await _assert_not_above(client, admin, ceiling)
    return EditableAdmin(
        username=str(admin.get("username")),
        raw=admin,
        ceiling=ceiling,
        can_update=can_update,
        can_reset=can_reset,
        password_editable=not await _uses_password_here(session, name, access.source),
    )


def _cap_bytes(raw: str) -> int:
    """The typed cap in bytes; empty and ``0`` are unlimited."""
    if not raw.strip():
        return 0
    try:
        gb = parse_float(raw)
    except ValueError:
        raise AdminEditRefused(BAD_DATA_LIMIT) from None
    if gb != gb or gb < 0 or gb * BYTES_PER_GB > MAX_BYTES:
        raise AdminEditRefused(BAD_DATA_LIMIT)
    return int(gb * BYTES_PER_GB)


def _cap_change(target: EditableAdmin, raw: str) -> dict[str, Any]:
    wanted = _cap_bytes(raw)
    if (raw.strip() or "0") == target.data_limit_text or wanted == int(target.raw.get("data_limit") or 0):
        return {}
    assert_data_limit_within(target.ceiling, wanted or None)
    return {"data_limit": wanted}


async def _role_change(client: Any, target: EditableAdmin, raw: str) -> dict[str, Any]:
    if not raw.strip():
        return {}
    if not raw.strip().isdecimal():
        raise AdminEditRefused(BAD_ROLE)
    wanted = int(raw)
    if wanted == target.role_id:
        return {}
    overrides = target.raw.get("permission_overrides")
    role_id, _ceiling = await resolve_new_admin_role(
        client, wanted, overrides=overrides if isinstance(overrides, Mapping) else None
    )
    return {"role_id": role_id}


async def _status_change(session: AsyncSession, target: EditableAdmin, enabled: bool) -> dict[str, Any]:
    if enabled == target.is_enabled:
        return {}
    if not enabled:
        return {"status": DISABLED}
    subscription = await get_subscription(session, target.username)
    if subscription is not None and subscription.access_status == STATUS_EXPIRED:
        raise AdminEditRefused(SUBSCRIPTION_EXPIRED)
    return {"status": "active"}


def _password_change(target: EditableAdmin, password: str) -> dict[str, Any]:
    if not password:
        return {}
    if not target.password_editable:
        raise AdminEditRefused(PASSWORD_ELSEWHERE)
    _name, error = validate_credentials(target.username, password)
    if error:
        raise AdminEditRefused(error)
    return {"password": password}


def _note_change(target: EditableAdmin, note: str) -> dict[str, Any]:
    cleaned = note.strip()
    if len(cleaned) > NOTE_MAX:
        raise AdminEditRefused(NOTE_TOO_LONG)
    return {} if cleaned == target.note.strip() else {"note": cleaned}


async def _remember_role(session: AsyncSession, username: str, role_id: int | None) -> None:
    """Keep the role id stored with the admin's web login in step with the panel."""
    row = await access_by_pg_username(session, username)
    if row is not None and row.pg_role_id != role_id:
        row.pg_role_id = role_id
        await session.commit()


async def save_admin_edit(session: AsyncSession, client: Any, username: str, form: AdminEditForm) -> SavedAdminEdit:
    """Send only what changed; ``changed`` is empty when nothing did."""
    target = await load_editable_admin(session, client, username)
    if not target.can_update:
        raise AdminEditRefused(NOT_ALLOWED)
    payload = {
        **await _role_change(client, target, form.role_raw),
        **_cap_change(target, form.data_limit_gb),
        **await _status_change(session, target, form.enabled),
        **_password_change(target, form.password),
        **_note_change(target, form.note),
    }
    saved = SavedAdminEdit(admin_id=target.admin_id, changed=tuple(FIELD_LABELS[key] for key in payload))
    if not payload:
        return saved
    await client.modify_admin(target.username, payload)
    # What the admin may do is read through its own account and held for a while.
    invalidate_capability_cache()
    if "role_id" in payload:
        await _remember_role(session, target.username, payload["role_id"])
        await follow_family_now(session, client, target.username)
    return saved


async def reset_admin_traffic(session: AsyncSession, client: Any, username: str) -> int | None:
    """Zero the admin's own traffic counter, its users keep theirs; the admin's id for the staff log."""
    target = await load_editable_admin(session, client, username)
    if not target.can_reset:
        raise AdminEditRefused(NOT_ALLOWED)
    await client.reset_admin_usage(target.username)
    return target.admin_id
