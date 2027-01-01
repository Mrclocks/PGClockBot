"""Deleting a plain PasarGuard admin and giving its users to another admin in the same step.

Only PasarGuard 6 can do both at once; an older panel ignores the request for the users and leaves them without an
owner, so the version is checked first. An admin of a shop is never deleted here, and neither a shop's admin nor a
customer's service changes hands: a shop's capacity and its charges follow the panel owner (see ``pg_user_owner``).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import UserService
from app.services.formatting import format_bytes
from app.services.numbers import to_fa_digits
from app.services.panel_identity import still_on_panel
from app.services.panel_ownership import users_of_admin
from app.services.pasarguard import PasarGuardError, is_panel_outage
from app.services.pg_admin_edit import NOT_ALLOWED, AdminEditRefused, EditableAdmin, load_editable_admin
from app.services.pg_admin_lifecycle import assert_may, forget_deleted_admin
from app.services.pg_admin_visibility import admins_visible_to_client
from app.services.pg_quota import merge_role_limits
from app.services.pg_role_ceiling import SCOPE_ALL, permission_level
from app.services.pg_user_owner import may_change_owner, shop_admin_names
from app.services.pg_version import panel_is_at_least

logger = logging.getLogger(__name__)

HANDOVER_MAJOR = 6
LINK_CHECK_BATCH = 500

NEEDS_NEW_PANEL = "انتقال کاربران هنگام حذف ادمین به پاسارگارد نسخهٔ ۶ یا تازه‌تر نیاز دارد."
NO_USERS = "این ادمین کاربری ندارد؛ از «حذف ادمین» استفاده کنید."
NO_TARGET = "ادمین فعالی که برای این کاربران جا داشته باشد نیست. نماینده‌ها مقصد انتقال نیستند."
BAD_TARGET = "ادمین مقصد دیگر در فهرست مجاز نیست یا سقفش جا ندارد؛ فهرست را تازه کنید."


@dataclass(frozen=True, slots=True)
class HandoverTarget:
    """An admin that may receive the users.

    ``limit`` is 0 when its traffic is not capped, and ``user_limit`` is ``None`` when its number of users is not.
    """

    admin_id: int
    username: str
    used: int
    limit: int
    user_count: int
    user_limit: int | None

    def has_room_for(self, users: int, traffic: int) -> bool:
        # The panel moves users past a role's cap without a word, and the admin could then make no user.
        fits_users = self.user_limit is None or self.user_count + users <= self.user_limit
        return fits_users and (not self.limit or self.used + traffic < self.limit)

    @property
    def room_text(self) -> str:
        parts = []
        if self.limit:
            parts.append(f"{format_bytes(self.limit - self.used)} جای خالی از {format_bytes(self.limit)}")
        if self.user_limit is not None:
            parts.append(f"جا برای {self.user_limit - self.user_count} کاربر")
        return to_fa_digits(" · ".join(parts)) or "بدون سقف"


@dataclass(frozen=True, slots=True)
class Handover:
    """What deleting ``username`` would move: its users, and the traffic the receiving admin takes over."""

    username: str
    user_count: int
    traffic: int
    targets: tuple[HandoverTarget, ...]

    @property
    def traffic_text(self) -> str:
        return to_fa_digits(format_bytes(self.traffic))

    def target(self, admin_id: int) -> HandoverTarget:
        """The chosen admin; ``ValueError`` with a safe message when it is not one of the offered ones."""
        found = next((target for target in self.targets if target.admin_id == admin_id), None)
        if found is None:
            raise AdminEditRefused(BAD_TARGET)
        return found


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def _assert_may_move_users(staff: dict[str, Any], admin: EditableAdmin) -> None:
    """The platform's own account, whose PasarGuard role may give away every user, not only its own."""
    users = admin.ceiling.permissions.get("users")
    granted = permission_level(users.get("set_owner")) if isinstance(users, Mapping) else 0
    if not may_change_owner(staff) or not (admin.ceiling.is_owner or granted >= SCOPE_ALL):
        raise AdminEditRefused(NOT_ALLOWED)


def _batches(users: Sequence[Mapping[str, Any]]) -> Iterator[Sequence[Mapping[str, Any]]]:
    for start in range(0, len(users), LINK_CHECK_BATCH):
        yield users[start:start + LINK_CHECK_BATCH]


async def _customer_service_count(session: AsyncSession, users: Sequence[Mapping[str, Any]]) -> int:
    """How many of these panel users are a bot customer's service."""
    found = 0
    for batch in _batches(users):
        linked = or_(
            and_(UserService.pg_user_id.in_([int(user["id"]) for user in batch]), still_on_panel()),
            func.lower(UserService.pg_username).in_([_norm(user.get("username")) for user in batch]),
        )
        found += int(await session.scalar(select(func.count()).select_from(UserService).where(linked)) or 0)
    return found


def _user_limit(admin: Mapping[str, Any]) -> int | None:
    role = admin.get("role")
    if isinstance(role, Mapping) and role.get("is_owner"):
        return None
    limit = merge_role_limits(dict(admin), None).get("max_users")
    return None if limit is None else int(limit)


def _target(admin: Mapping[str, Any]) -> HandoverTarget:
    return HandoverTarget(
        admin_id=int(admin["id"]), username=str(admin["username"]),
        used=int(admin.get("used_traffic") or 0), limit=int(admin.get("data_limit") or 0),
        user_count=int(admin.get("total_users") or 0), user_limit=_user_limit(admin),
    )


async def _targets(
    session: AsyncSession, client: Any, leaving: str, *, users: int, traffic: int
) -> tuple[HandoverTarget, ...]:
    """Active admins with room for the users and their traffic, without the leaving one and without shops."""
    listed = [
        admin for admin in await admins_visible_to_client(session, client, await client.get_admins())
        if admin.get("id") and admin.get("username") and _norm(admin.get("status") or "active") == "active"
        and _norm(admin.get("username")) != _norm(leaving)
    ]
    shops = await shop_admin_names(session, {_norm(admin["username"]) for admin in listed})
    found = (_target(admin) for admin in listed if _norm(admin["username"]) not in shops)
    return tuple(sorted((target for target in found if target.has_room_for(users, traffic)), key=lambda t: t.username.lower()))


async def load_handover(session: AsyncSession, client: Any, staff: dict[str, Any], username: str) -> Handover:
    """Everything to show before the admin is deleted; ``ValueError`` with a safe message when it may not be."""
    assert_may(staff, "delete")
    admin = await load_editable_admin(session, client, username)
    _assert_may_move_users(staff, admin)
    if not await panel_is_at_least(client, HANDOVER_MAJOR):
        raise AdminEditRefused(NEEDS_NEW_PANEL)
    users = await users_of_admin(client, admin.username)
    if not users:
        raise AdminEditRefused(NO_USERS)
    if linked := await _customer_service_count(session, users):
        raise AdminEditRefused(
            f"{to_fa_digits(linked)} کاربر این ادمین سرویس مشتری ربات است و مالکش از اینجا عوض نمی‌شود؛ چیزی تغییر نکرد."
        )
    traffic = sum(int(user.get("used_traffic") or 0) for user in users)
    targets = await _targets(session, client, admin.username, users=len(users), traffic=traffic)
    if not targets:
        raise AdminEditRefused(NO_TARGET)
    return Handover(username=admin.username, user_count=len(users), traffic=traffic, targets=targets)


async def _is_gone(client: Any, username: str) -> bool:
    try:
        gate, _admin = await client.get_admin_gate(username)
    except (PasarGuardError, httpx.HTTPError):
        logger.warning("could not check whether the admin was deleted", exc_info=True)
        return False
    return gate == "missing"


async def delete_admin_moving_users(
    session: AsyncSession, client: Any, staff: dict[str, Any], username: str, target_id: int
) -> tuple[Handover, HandoverTarget]:
    """Delete the admin and give its users to ``target_id``; the panel does both or neither.

    Everything is checked again first. After a lost answer the panel is asked whether the admin is gone: if it is, the
    users moved with it. A repeat cannot move them twice, because the admin no longer exists.
    """
    handover = await load_handover(session, client, staff, username)
    target = handover.target(target_id)
    # Nothing is pending here; this only gives the connection back while the panel works.
    await session.commit()
    try:
        await client.delete_admin_moving_users(handover.username, target.admin_id)
    except (PasarGuardError, httpx.HTTPError) as exc:
        if not is_panel_outage(exc) or not await _is_gone(client, handover.username):
            raise
    await forget_deleted_admin(session, handover.username)
    return handover, target


def handover_reason(handover: Handover, target: HandoverTarget, reason: str) -> str:
    """The staff log's line about the deletion."""
    return f"{handover.username} ← {handover.user_count} کاربر به {target.username}: {reason}"
