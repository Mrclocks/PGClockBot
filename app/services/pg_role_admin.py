"""List, create, change and delete PasarGuard roles; only the panel's owner may, checked live before each write."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerPlan
from app.services.pasarguard import PasarGuardError
from app.services.pg_access import clear_platform_pg_capability_cache
from app.services.pg_role_ceiling import load_creator_ceiling
from app.services.pg_role_form import role_change, role_row, role_stamp

# PasarGuard refuses to delete the three roles it ships with.
BUILT_IN_ROLE_IDS = frozenset({1, 2, 3})
CONFLICT = 409

OWNER_ONLY = "مدیریت نقش‌ها فقط برای حساب مالک پاسارگارد است"
NOT_FOUND = "این نقش در پاسارگارد پیدا نشد"
OWNER_ROLE_LOCKED = "نقش مالک تغییر نمی‌کند"
BUILT_IN_LOCKED = "نقش‌های اصلی پاسارگارد حذف نمی‌شوند"
CHANGED_MEANWHILE = "این نقش بعد از باز شدن فرم تغییر کرده است؛ دوباره بازش کنید"
NAME_TAKEN = "نقشی با این نام وجود دارد"
ROLE_IN_USE = "ادمینی این نقش را دارد؛ اول نقش او را عوض کنید"


class RoleRefused(ValueError):
    """The change was refused; the message is safe to show."""


async def _assert_live_owner(client: Any) -> None:
    if not (await load_creator_ceiling(client)).is_owner:
        raise RoleRefused(OWNER_ONLY)


async def list_roles(client: Any) -> list[dict[str, Any]]:
    await _assert_live_owner(client)
    return [role_row(role, BUILT_IN_ROLE_IDS) for role in await client.get_admin_roles_with_limits() if role.get("id")]


async def load_choices(client: Any) -> dict[str, dict[int, str]]:
    groups, templates = await client.get_groups_simple(), await client.get_user_templates_simple()
    return {
        noun: {int(item["id"]): str(item.get("name") or item["id"]) for item in items if item.get("id")}
        for noun, items in (("groups", groups), ("templates", templates))
    }


async def load_new_role(client: Any) -> dict[str, Any]:
    """What a new role starts from: nothing allowed, no limits."""
    await _assert_live_owner(client)
    return {}


async def load_editable_role(client: Any, role_id: int) -> dict[str, Any]:
    """The role as the panel has it; refuses the owner role and an account that is not the owner."""
    await _assert_live_owner(client)
    role = await client.get_admin_role(role_id)
    if not isinstance(role, Mapping) or role.get("id") != role_id:
        raise RoleRefused(NOT_FOUND)
    if role.get("is_owner"):
        raise RoleRefused(OWNER_ROLE_LOCKED)
    return dict(role)


async def create_role(client: Any, form: Mapping[str, Any]) -> dict[str, Any]:
    await _assert_live_owner(client)
    change = role_change(form, {}, await load_choices(client))
    try:
        created = await client.create_admin_role(change)
    except PasarGuardError as exc:
        raise _named(exc, NAME_TAKEN) from exc
    return created if isinstance(created, dict) else {}


async def edit_role(client: Any, role_id: int, form: Mapping[str, Any]) -> dict[str, Any]:
    """Save the posted form and return what was sent; nothing is sent when nothing changed."""
    role = await load_editable_role(client, role_id)
    if str(form.get("stamp") or "") != role_stamp(role):
        raise RoleRefused(CHANGED_MEANWHILE)
    change = role_change(form, role, await load_choices(client))
    if change:
        try:
            await client.modify_admin_role(role_id, change)
        except PasarGuardError as exc:
            raise _named(exc, NAME_TAKEN) from exc
        finally:
            # Also after an unknown outcome: signed-in admins must not keep what the role may have lost.
            clear_platform_pg_capability_cache()
    return change


async def delete_role(session: AsyncSession, client: Any, role_id: int) -> str:
    """Delete an unused role and return its name."""
    if role_id in BUILT_IN_ROLE_IDS:
        raise RoleRefused(BUILT_IN_LOCKED)
    plan = await session.scalar(select(ResellerPlan.name).where(ResellerPlan.pg_role_id == role_id).limit(1))
    await session.commit()  # The panel is called next; no transaction stays open meanwhile.
    if plan is not None:
        raise RoleRefused(f"پلن نمایندگی «{plan}» این نقش را می‌دهد؛ اول نقش آن پلن را عوض کنید")
    role = await load_editable_role(client, role_id)
    try:
        await client.delete_admin_role(role_id)
    except PasarGuardError as exc:
        raise _named(exc, ROLE_IN_USE) from exc
    return str(role.get("name") or role_id)


def _named(exc: PasarGuardError, conflict: str) -> Exception:
    """PasarGuard's conflict in Persian; any other refusal keeps its own text."""
    return RoleRefused(conflict) if exc.status_code == CONFLICT else exc
