"""Entry of the tickets between shops and the platform, shared by the ticket queue and their handler."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton

PANEL_TICKETS_ROOT = "pnt"
PANEL_TICKETS_CALLBACK = f"{PANEL_TICKETS_ROOT}:l:0"


def panel_tickets_button(*, is_platform: bool) -> InlineKeyboardButton:
    label = "🏢 تیکت‌های نمایندگان" if is_platform else "🏢 تیکت به مدیریت"
    return InlineKeyboardButton(text=label, callback_data=PANEL_TICKETS_CALLBACK)
