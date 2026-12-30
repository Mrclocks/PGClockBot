"""Buttons of a PasarGuard user's card: only what the person's own role may do with this user."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.bot import keyboards as kb
from app.bot.pg_entries import PG_USERS_CALLBACK, user_card, user_devices
from app.bot.pg_forms import open_callback
from app.bot.pg_people_forms import OWNER_FORM
from app.bot.pg_user_form import USER_FORM
from app.services.pg_access import staff_pg_action, staff_user_actions
from app.services.pg_user_owner import may_change_owner


def user_card_markup(user: Mapping[str, Any], staff: dict[str, Any] | None) -> InlineKeyboardMarkup:
    """Every button is checked again when it is tapped; hiding one only keeps the card short."""
    user_id, staff = int(user["id"]), staff or {}
    may = staff_user_actions(staff)
    is_off = str(user.get("status") or "") == "disabled"
    toggle = (may["enable"], "✅ فعال‌سازی", f"adm:pg:en:{user_id}") if is_off else (
        may["disable"], "🚫 غیرفعال‌سازی", f"adm:pg:dis:{user_id}"
    )
    entries = (
        (may["update"], "✏️ ویرایش", open_callback(USER_FORM.key, user_id)),
        (may["read"], "🔗 لینک ساب", f"{user_card(user_id)}:link"),
        toggle,
        (may["reset_usage"], "♻️ ریست حجم", f"adm:pg:reset:{user_id}"),
        (staff_pg_action(staff, "hwids", "read"), "📱 دستگاه‌ها", user_devices(user_id)),
        (may_change_owner(staff), "🔀 تغییر مالک", open_callback(OWNER_FORM.key, user_id)),
        (may["revoke_sub"], "🔗 تغییر لینک", f"adm:pg:rev:{user_id}"),
        (may["delete"], "🗑 حذف", f"{user_card(user_id)}:delask"),
    )
    buttons = [InlineKeyboardButton(text=text, callback_data=data) for allowed, text, data in entries if allowed]
    rows = [buttons[index:index + 2] for index in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(inline_keyboard=[*rows, [kb.back_button(None, PG_USERS_CALLBACK)]])
