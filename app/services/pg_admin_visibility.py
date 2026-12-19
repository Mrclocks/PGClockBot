"""Which PasarGuard admins a panel account may list and act on.

PasarGuard shows every admin to any admin that may read admins, not only the ones
it created, and keeps no record of the creator. When the bot's panel account is
not the panel owner, PGClockBot lists and acts only on admins this platform
created or manages: shops, web-panel staff, representatives, and admins created
from the «ادمین‌ها» page (``pg_admin_creations``), plus the account itself. The
panel owner sees every admin.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, func, select, union
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import CompoundSelect

from app.db.models import OrgPrincipal, PgAdminCreation, PgStaffAccess, ResellerProfile
from app.services.pg_role_ceiling import RoleCeilingError, load_creator_ceiling

logger = logging.getLogger(__name__)

ADMIN_OUT_OF_SCOPE = "این ادمین زیرمجموعهٔ حساب پاسارگارد ربات نیست و نمی‌توانید آن را مدیریت کنید."
# One lookup never names more admins than this; a longer panel list is checked in chunks.
LOOKUP_CHUNK = 500


@dataclass(frozen=True, slots=True)
class AdminScope:
    """The admins one panel account may see: all of them, or only those this platform manages."""

    sees_every_admin: bool
    viewer_username: str | None = None


def _norm(username: Any) -> str:
    return str(username or "").strip().lower()


async def load_admin_scope(client: Any) -> AdminScope:
    """Scope of the panel account behind ``client``; an unreadable account sees only managed admins."""
    try:
        ceiling = await load_creator_ceiling(client)
    except RoleCeilingError:
        logger.warning("PasarGuard account unreadable; admin list limited to managed admins", exc_info=True)
        return AdminScope(sees_every_admin=False)
    return AdminScope(sees_every_admin=ceiling.is_owner, viewer_username=ceiling.username)


def _managed_names_query(names: Sequence[str]) -> CompoundSelect:
    sources = (
        ResellerProfile.pg_admin_username,
        PgStaffAccess.pg_username,
        OrgPrincipal.pg_username,
        PgAdminCreation.pg_username,
    )
    return union(*(select(func.lower(column)).where(func.lower(column).in_(names)) for column in sources))


async def managed_admin_names(session: AsyncSession, usernames: Iterable[str]) -> set[str]:
    """The lower-cased ``usernames`` that this platform created or manages."""
    wanted = sorted({name for name in map(_norm, usernames) if name})
    found: set[str] = set()
    for start in range(0, len(wanted), LOOKUP_CHUNK):
        chunk = wanted[start : start + LOOKUP_CHUNK]
        found.update(row[0] for row in (await session.execute(_managed_names_query(chunk))).all())
    return found


async def visible_admins(
    session: AsyncSession, scope: AdminScope, admins: Sequence[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """``admins`` (as the panel listed them) narrowed to ``scope``."""
    if scope.sees_every_admin:
        return list(admins)
    allowed = await managed_admin_names(session, (admin.get("username") for admin in admins))
    if scope.viewer_username:
        allowed.add(_norm(scope.viewer_username))
    return [admin for admin in admins if _norm(admin.get("username")) in allowed]


async def admins_visible_to_client(
    session: AsyncSession | None, client: Any, admins: Sequence[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """``admins`` narrowed to the account behind ``client``; without a session, only its own row."""
    scope = await load_admin_scope(client)
    if scope.sees_every_admin:
        return list(admins)
    if session is None:
        own = _norm(scope.viewer_username)
        return [admin for admin in admins if own and _norm(admin.get("username")) == own]
    return await visible_admins(session, scope, admins)


async def admin_in_scope(session: AsyncSession, scope: AdminScope, username: str) -> bool:
    """True when the account behind ``scope`` may act on the admin ``username``."""
    name = _norm(username)
    if not name:
        return False
    if scope.sees_every_admin or name == _norm(scope.viewer_username):
        return True
    return name in await managed_admin_names(session, [name])


async def record_admin_creation(session: AsyncSession, *, pg_username: str, created_by: str | None) -> None:
    """Remember an admin created from the panel page; a repeat for the same name is a no-op."""
    statement = insert(PgAdminCreation).values(
        pg_username=str(pg_username).strip()[:128],
        created_by=(str(created_by).strip()[:128] or None) if created_by else None,
    )
    await session.execute(statement.on_conflict_do_nothing())


async def forget_admin_creation(session: AsyncSession, *, pg_username: str) -> None:
    """Drop the record of a deleted admin, so a later admin of the same name is not taken for it."""
    await session.execute(delete(PgAdminCreation).where(func.lower(PgAdminCreation.pg_username) == _norm(pg_username)))
