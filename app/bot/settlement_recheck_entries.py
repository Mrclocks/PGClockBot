"""Entry of the staff re-check of a card gateway payment, shared by its notice and its handler."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton

RECHECK_PREFIX = "stl:rc:"


def recheck_button(settlement_id: int) -> InlineKeyboardButton:
    return InlineKeyboardButton(text="🔄 بررسی دوباره", callback_data=f"{RECHECK_PREFIX}{int(settlement_id)}")
