"""Hand a PasarGuard user to another panel admin, from the platform's own users page.

Only the platform account does this. A user that is a bot customer's service, and a user or an
admin of a shop, stays where it is: a shop's capacity, its wallet charges and which shop may manage
the service all follow the panel owner, so moving it here would go around them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, func, or_, select, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import OrgPrincipal, ResellerProfile, UserService
from app.services.panel_identity import still_on_panel
from app.services.pg_access import staff_pg_action
from app.services.pg_admin_visibility import AdminScope, visible_admins
from app.services.pg_role_ceiling import load_creator_ceiling, permission_level
from app.services.pg_user_scope import pg_user_owner_username
from app.services.shop_scope import is_platform_admin

NOT_ALLOWED = "حساب پاسارگاردی که پنل با آن وصل است اجازهٔ تغییر مالک کاربر را ندارد."
NOT_FOUND = "این کاربر در پاسارگارد پیدا نشد یا خارج از دسترسی شماست."
LINKED_SERVICE = "این کاربر سرویس یک مشتری ربات است و مالکش از اینجا عوض نمی‌شود."
SHOP_OWNER = "مالک این کاربر یک نماینده است؛ کاربرهای نماینده از اینجا جابه‌جا نمی‌شوند."
BAD_TARGET = "ادمین انتخاب‌شده در فهرست ادمین‌های مجاز نیست."
SAME_OWNER = "این کاربر همین حالا متعلق به همین ادمین است."


def may_change_owner(staff: Mapping[str, Any] | None) -> bool:
    """The platform's own account, with ``users.set_owner`` in its PasarGuard role."""
    return is_platform_admin(staff) and staff_pg_action(staff, "users", "set_owner")


class OwnerChangeRefused(ValueError):
    """The user cannot be moved; the message is safe to show staff."""


@dataclass(frozen=True, slots=True)
class OwnerChange:
    """A movable user with its owner and the admins it may go to."""

    user_id: int
    username: str
    owner: str
    candidates: tuple[str, ...]


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


async def _shop_admin_names(session: AsyncSession, names: set[str]) -> set[str]:
    """The ``names`` that are a shop's or a representative's panel account."""
    if not names:
        return set()
    sources = (ResellerProfile.pg_admin_username, OrgPrincipal.pg_username)
    query = union(*(select(func.lower(column)).where(func.lower(column).in_(names)) for column in sources))
    return {row[0] for row in (await session.execute(query)).all()}


async def _is_customer_service(session: AsyncSession, user_id: int, username: str) -> bool:
    linked = select(UserService.id).where(
        or_(and_(UserService.pg_user_id == user_id, still_on_panel()), func.lower(UserService.pg_username) == _norm(username))
    )
    return await session.scalar(linked.limit(1)) is not None


async def load_owner_change(session: AsyncSession, client: Any, user: Mapping[str, Any] | None) -> OwnerChange:
    """The admins ``user`` may be handed to; ``ValueError`` with a safe message when it may not move."""
    ceiling = await load_creator_ceiling(client)
    users = ceiling.permissions.get("users")
    allowed = isinstance(users, Mapping) and permission_level(users.get("set_owner")) > 0
    if not (ceiling.is_owner or allowed):
        raise OwnerChangeRefused(NOT_ALLOWED)
    if not user or not user.get("id"):
        raise OwnerChangeRefused(NOT_FOUND)
    user_id, username, owner = int(user["id"]), str(user.get("username") or ""), pg_user_owner_username(user)
    if await _is_customer_service(session, user_id, username):
        raise OwnerChangeRefused(LINKED_SERVICE)
    scope = AdminScope(sees_every_admin=ceiling.is_owner, viewer_username=ceiling.username)
    admins = await visible_admins(session, scope, await client.get_admins_simple())
    names = {_norm(admin.get("username")): str(admin.get("username")) for admin in admins if admin.get("username")}
    shops = await _shop_admin_names(session, {*names, owner} - {"", _norm(ceiling.username)})
    if owner in shops:
        raise OwnerChangeRefused(SHOP_OWNER)
    candidates = sorted((name for key, name in names.items() if key not in shops and key != owner), key=str.lower)
    return OwnerChange(user_id=user_id, username=username, owner=owner, candidates=tuple(candidates))


async def change_owner(session: AsyncSession, client: Any, user: Mapping[str, Any] | None, target: str) -> str:
    """Move the user to ``target`` and return the admin's exact name."""
    change = await load_owner_change(session, client, user)
    wanted = _norm(target)
    if wanted and wanted == change.owner:
        raise OwnerChangeRefused(SAME_OWNER)
    match = next((name for name in change.candidates if _norm(name) == wanted), None)
    if match is None:
        raise OwnerChangeRefused(BAD_TARGET)
    await client.set_owner_by_id(change.user_id, match)
    return match
