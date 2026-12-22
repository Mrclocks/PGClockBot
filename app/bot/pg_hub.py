"""«🖥 پاسارگارد» in the bot: one button per section, in the web panel's order, for what the person's role opens."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from aiogram.types import InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import auth
from app.bot.admin_menu_entries import ADMIN_HOME_CALLBACK, CONNECTION_STATUS
from app.bot.edit_mode import editable_screen
from app.bot.hub_entries import HubEntry
from app.bot.nav_inline import _hub_entry_button, _pack_hub_keyboard
from app.bot.pg_entries import (
    PG_ADMINS,
    PG_CREATE_USER,
    PG_GROUPS,
    PG_HOSTS,
    PG_INBOUNDS,
    PG_NODES,
    PG_ROLES,
    PG_STATS,
    PG_TEMPLATES,
    PG_USERS,
)
from app.db.models import BotUser
from app.services.bot_pg_page_authz import authorize_bot_pg_page
from app.services.pg_user_scope import is_platform_pg_owner

logger = logging.getLogger(__name__)

# (the page whose access opens the section, its button)
SECTIONS: tuple[tuple[str, HubEntry], ...] = (
    ("pg_overview", PG_STATS),
    ("pg_users", PG_USERS),
    ("pg_admins", PG_ADMINS),
    ("pg_nodes", PG_NODES),
    ("pg_groups", PG_GROUPS),
    ("pg_hosts", PG_HOSTS),
    ("pg_templates", PG_TEMPLATES),
    ("pg_inbounds", PG_INBOUNDS),
)


@dataclass(frozen=True, slots=True)
class PgHubAccess:
    """What this person's PasarGuard role opens; nothing by default."""

    pages: frozenset[str] = field(default_factory=frozenset)
    can_create_user: bool = False
    can_list_users: bool = False
    can_manage_roles: bool = False


# Everything, for the menu editor only.
FULL_ACCESS = PgHubAccess(frozenset(page for page, _entry in SECTIONS), True, True, True)


def _section_entries(access: PgHubAccess) -> list[HubEntry]:
    entries: list[HubEntry] = []
    for page, entry in SECTIONS:
        if page not in access.pages:
            continue
        if entry is PG_USERS and not access.can_list_users:
            # The list holds the create button; a role that only creates gets it here.
            entries += [PG_CREATE_USER] if access.can_create_user else []
            continue
        entries.append(entry)
        if entry is PG_ADMINS and access.can_manage_roles:
            entries.append(PG_ROLES)
    return entries


@editable_screen("a.pg")
def pg_hub_keyboard(
    ui: dict | None, access: PgHubAccess, *, back_callback: str = ADMIN_HOME_CALLBACK, is_owner: bool = False
) -> InlineKeyboardMarkup:
    """The sections; the platform owner also gets the connection status, the one thing that works without a panel."""
    entries = [*_section_entries(access), *([CONNECTION_STATUS] if is_owner else [])]
    return _pack_hub_keyboard([_hub_entry_button(ui, entry) for entry in entries], ui, back_callback=back_callback)


async def _may_manage_roles(session: AsyncSession, db_user: BotUser, pages: frozenset[str]) -> bool:
    if "pg_admins" not in pages:
        return False
    gate = await authorize_bot_pg_page(session, db_user=db_user, page="pg_admins", owner_only=True)
    return gate.allowed and is_platform_pg_owner(gate.staff)


async def load_hub_access(
    session: AsyncSession, db_user: BotUser, *, is_reseller_bot: bool = False,
    reseller_profile_id: int | None = None, reseller_owner_id: int | None = None,
) -> PgHubAccess:
    """The person's access now. A failed check hides every section, never the menu."""
    identity = {
        "is_reseller_bot": is_reseller_bot, "reseller_profile_id": reseller_profile_id,
        "reseller_owner_id": reseller_owner_id,
    }
    try:
        pages = await auth.bot_migrated_pg_features(session, db_user, **identity)
        return PgHubAccess(
            pages=pages,
            can_create_user=await auth.bot_pg_can_create_user(session, db_user, **identity),
            can_list_users=await auth.bot_pg_can_list_users(session, db_user, **identity),
            can_manage_roles=not is_reseller_bot and await _may_manage_roles(session, db_user, pages),
        )
    except Exception:  # noqa: BLE001 - deny by default; the menu itself must still open
        logger.warning("pg hub: the access check failed", exc_info=True)
        return PgHubAccess()
