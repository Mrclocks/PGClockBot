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

# These lead to a page of the web panel; every other one has its screen in the Mini App.
WEB_ONLY = frozenset({
    "sale", "pg_users", "pg_user_new", "backup", "update", "inbox", "trial_users", "campaigns", "club", "channels",
    "pg_overview", "pg_nodes", "bot_settings", "payment_settings", "staff_actions",
})
# A tile is narrow, and «پلن جدید» starts here from the list of plans.
_LABELS = {"plan": "پلن‌ها", "reports": "گزارش", "discount": "تخفیف"}


def shortcut_items(shortcuts: Iterable[Shortcut]) -> list[dict[str, str]]:
    """The tiles; ``path`` is the web panel's page of one that has no screen here."""
    return [
        {"id": s.key, "label": _LABELS.get(s.key, s.label), "path": s.href if s.key in WEB_ONLY else ""} for s in shortcuts
    ]


async def shortcut_choice(session: AsyncSession, who: MiniStaff) -> dict[str, Any]:
    found = await load_home_shortcuts(session, await desk_staff(session, who), MINIAPP_HOME)
    return {
        "chosen": shortcut_items(found.chosen), "others": shortcut_items(found.others),
        "limit": MAX_SHORTCUTS,
    }


async def choose_shortcuts(session: AsyncSession, who: MiniStaff, keys: Iterable[str]) -> None:
    """Store the choice in its order; ``ValueError`` for one this person may not open, or too many."""
    await save_home_shortcuts(session, await desk_staff(session, who), keys, MINIAPP_HOME)
