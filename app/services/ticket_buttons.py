"""The look of ticket buttons everywhere: answering is green, closing is red, menus two to a row."""

from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import InlineKeyboardButton

ANSWER_STYLE = "success"
CLOSE_STYLE = "danger"
ROW_SIZE = 2


def answer_button(text: str, callback_data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=callback_data, style=ANSWER_STYLE)


def close_button(text: str, callback_data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=callback_data, style=CLOSE_STYLE)


def two_columns(buttons: Sequence[InlineKeyboardButton]) -> list[list[InlineKeyboardButton]]:
    """``buttons`` two to a row, in order; an odd last one gets the row to itself."""
    return [list(buttons[i:i + ROW_SIZE]) for i in range(0, len(buttons), ROW_SIZE)]
