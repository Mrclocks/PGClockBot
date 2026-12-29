"""«میان‌بر» of the Mini App's staff home: each person picks their own tiles, apart from the web panel's home.

What a person may pick is decided by the panel's own list (``home_shortcuts``). A shortcut that has no screen here
opens the web panel, so the window shows it only while the panel has an address.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.home_shortcuts import (
    MAX_SHORTCUTS,
    MINIAPP_HOME,
    Shortcut,
    load_home_shortcuts,
    save_home_shortcuts,
)
from app.services.miniapp_staff import MiniStaff
from app.services.miniapp_staff_actor import desk_staff
from app.services.pg_access import PG_FEATURE_KEYS
from app.services.representative_rights import attach_family_rights

# These lead to a page of the web panel; every other one has its screen in the Mini App.
WEB_ONLY = frozenset({
    "sale", "pg_users", "pg_user_new", "backup", "update", "inbox", "trial_users", "campaigns", "club", "channels",
    "pg_overview", "pg_nodes", "my_subscription", "bot_settings", "payment_settings",
    "staff_actions",
})
# A tile is narrow, and «پلن جدید» starts here from the list of plans.
_LABELS = {"plan": "پلن‌ها", "reports": "گزارش", "discount": "تخفیف"}


def shortcut_items(shortcuts: Iterable[Shortcut]) -> list[dict[str, str]]:
    """The tiles; ``path`` is the web panel's page of one that has no screen here."""
    return [
        {"id": s.key, "label": _LABELS.get(s.key, s.label), "path": s.href if s.key in WEB_ONLY else ""} for s in shortcuts
    ]


async def shortcut_viewer(session: AsyncSession, who: MiniStaff) -> dict[str, Any]:
    """The caller with the rights the list of shortcuts reads; ``StaffDenied`` when they hold no office.

    The owner's PasarGuard pages open in the web panel, which checks them again; the PasarGuard rights of a shop are
    not read here, because that asks the VPN panel on every visit of the home.
    """
    record = await attach_family_rights(session, await desk_staff(session, who))
    if who.shop_id is None:
        record |= {"pg_permissions": list(PG_FEATURE_KEYS), "pg_user_actions": {"create": True}}
    return record


async def shortcut_choice(session: AsyncSession, who: MiniStaff) -> dict[str, Any]:
    found = await load_home_shortcuts(session, await shortcut_viewer(session, who), MINIAPP_HOME)
    places = {shortcut.key: place for place, shortcut in enumerate(found.offered)}

    def rows(shortcuts: Iterable[Shortcut]) -> list[dict[str, Any]]:
        # ``place`` is where a row goes back to when it is turned off.
        return [{**item, "place": places[item["id"]]} for item in shortcut_items(shortcuts)]

    return {"chosen": rows(found.chosen), "others": rows(found.others), "limit": MAX_SHORTCUTS,
            "default_keys": list(found.default_keys)}


async def choose_shortcuts(session: AsyncSession, who: MiniStaff, keys: Iterable[str]) -> None:
    """Store the choice in its order; ``ValueError`` for one this person may not open, or too many."""
    await save_home_shortcuts(session, await shortcut_viewer(session, who), keys, MINIAPP_HOME)
