"""Where the wizard's migration stands: one private file, plus the old bot's sign-in while it is needed."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from app.config import DATA_DIR
from app.runtime import BOOT_ID
from app.services.backup_env import write_private_file
from app.services.bot_migration.bundle import BotIdentity
from app.services.setup_wizard import current_setup_values

logger = logging.getLogger(__name__)

FOLDER = DATA_DIR / "bot_migration"
BUNDLE_FILE = FOLDER / "source.bin"
STATE_FILE = FOLDER / "state.json"
IDENTITY_FILE = FOLDER / "identity.json"
REPORT_FILE = FOLDER / "report.csv"
SHOP_WALLETS_FILE = FOLDER / "shop_wallets.json"

EMPTY, UPLOADED, CHECKING, READY, IMPORTING, DONE = "empty", "uploaded", "checking", "ready", "importing", "done"
RUNNING = frozenset({CHECKING, IMPORTING})
FALLBACK = {CHECKING: UPLOADED, IMPORTING: READY}
INTERRUPTED = "سرویس وسط کار دوباره راه‌اندازی شد؛ چیزی ذخیره نشده بود. دوباره ادامه دهید."


def write_state(state: dict[str, Any]) -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    draft = STATE_FILE.with_suffix(".tmp")
    write_private_file(draft, json.dumps({**state, "boot_id": BOOT_ID}, ensure_ascii=False))
    os.replace(draft, STATE_FILE)


def load_state() -> dict[str, Any]:
    """The saved progress; a step that a restart cut off goes back to the page before it."""
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"phase": EMPTY}
    except (OSError, ValueError):
        logger.warning("migration progress file unreadable; starting over", exc_info=True)
        return {"phase": EMPTY}
    if not isinstance(state, dict) or state.get("phase") not in {EMPTY, UPLOADED, READY, DONE, *RUNNING}:
        return {"phase": EMPTY}
    if state["phase"] in RUNNING and state.get("boot_id") != BOOT_ID:
        state = {**state, "phase": FALLBACK[state["phase"]], "error": INTERRUPTED}
        write_state(state)
    return state


def migration_pending() -> bool:
    """A file is waiting to be imported, so the wizard should not end without it."""
    return load_state()["phase"] not in {EMPTY, DONE}


def saved_identity() -> BotIdentity:
    """The old bot's sign-in, for the wizard's bot step; empty once the import is done."""
    try:
        value = json.loads(IDENTITY_FILE.read_text(encoding="utf-8"))
        return BotIdentity(
            token=str(value["token"]), username=str(value["username"]), admin_ids=[int(i) for i in value["admin_ids"]]
        )
    except (OSError, ValueError, KeyError, TypeError):
        return BotIdentity()


def old_bot_token() -> str:
    """The token of the bot being moved: from the file, else the one typed in the wizard. Never logged or shown."""
    return saved_identity().token or (current_setup_values().get("BOT_TOKEN") or "").strip()


def panel_connected() -> bool:
    values = current_setup_values()
    return bool((values.get("PG_BASE_URL") or "").strip()) and bool(
        (values.get("PG_API_KEY") or "").strip() or (values.get("PG_PASSWORD") or "").strip()
    )
