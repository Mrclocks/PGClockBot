"""The bot menu switches, set per bot (platform or shop): auto cleanup, an always-open menu, the restart row,
the delete button under the messages the chat keeps and the cleanup of reviewed receipts."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

KEY_ENABLED = "chat_cleanup_enabled"
KEY_PERSISTENT_MENU = "menu_keyboard_persistent"
KEY_RESTART_BUTTON = "show_restart_button"
KEY_RECORD_DELETE_BUTTON = "record_delete_button"
KEY_REVIEWED_RECEIPT_CLEANUP = "reviewed_receipt_cleanup"
_OFF = {"0", "false", "no", "off", ""}
# The same switches as the web «پاک‌سازی چت» card, as (key, label, kind) rows of the bot settings.
BOT_FIELDS: tuple[tuple[str, str, str], ...] = (
    (KEY_ENABLED, "پاک‌سازی خودکار صفحهٔ ربات", "toggle"),
    (KEY_PERSISTENT_MENU, "کیبورد همیشه باز", "toggle"),
    (KEY_RESTART_BUTTON, "نمایش دکمهٔ شروع مجدد", "toggle"),
    (KEY_RECORD_DELETE_BUTTON, "دکمهٔ حذف زیر پیام‌های ماندگار", "toggle"),
    (KEY_REVIEWED_RECEIPT_CLEANUP, "حذف خودکار رسیدهای بررسی‌شده", "toggle"),
)
SWITCH_KEYS = tuple(key for key, _label, _kind in BOT_FIELDS)
GROUP_TITLE = "صفحهٔ چت"


def is_chat_cleanup_on(ui: Mapping[str, Any] | None) -> bool:
    """On unless this bot switched it off."""
    return str((ui or {}).get(KEY_ENABLED) or "").strip().lower() not in {"0", "false", "no", "off"}


def is_menu_keyboard_persistent(ui: Mapping[str, Any] | None) -> bool:
    """Off unless this bot switched it on: the menu comes back by itself after typing."""
    return str((ui or {}).get(KEY_PERSISTENT_MENU) or "").strip().lower() not in _OFF


def is_record_delete_button_on(ui: Mapping[str, Any] | None) -> bool:
    """On unless this bot switched it off; False without settings, for a bot that answers no taps."""
    if ui is None:
        return False
    return str(ui.get(KEY_RECORD_DELETE_BUTTON) or "").strip().lower() not in {"0", "false", "no", "off"}


def is_reviewed_receipt_cleanup_on(ui: Mapping[str, Any] | None) -> bool:
    """Off unless this bot switched it on: a decided receipt card leaves the staff chats."""
    return str((ui or {}).get(KEY_REVIEWED_RECEIPT_CLEANUP) or "").strip().lower() not in _OFF


def chat_cleanup_payload(form: Mapping[str, Any]) -> dict[str, str]:
    """The setting rows a menu settings form saves; an unticked box posts nothing and means off."""
    return {key: "1" if str(form.get(key) or "") == "1" else "0" for key in SWITCH_KEYS}
