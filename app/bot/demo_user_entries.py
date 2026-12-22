"""Entry of the demo user screen, shared by the customer cards and their handler."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton

DEMO_ROOT = "dmu"


def demo_user_button(user_id: int) -> InlineKeyboardButton:
    """Opens the screen that marks one customer as a test customer."""
    return InlineKeyboardButton(text="🧪 کاربر دمو", callback_data=f"{DEMO_ROOT}:v:{int(user_id)}")
