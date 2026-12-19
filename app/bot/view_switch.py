"""Buttons that switch how a screen shows its content: tabs (a period, a kind) and sort orders.

They sit inside the rich message, under its title and above the content, so the keyboard keeps
only the list's own rows and actions. A screen shown as plain text (rich refused or switched off)
gets the same buttons as the first rows of its keyboard instead. The chosen option is drawn in the
primary style; in the keyboard it also carries «✓», since a keyboard cannot rely on colour alone.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputRichBlockButtons,
    InputRichBlockParagraph,
    InputRichBlockSectionHeading,
    InputRichMessage,
    RichMessageButton,
)

from app.services.rich_report import TITLE_SIZE
from app.services.rich_text import html_rich_pieces

ACTIVE_STYLE = "primary"
ACTIVE_MARK = "✓ "
# Three short options fit one row; four read best as two pairs; more go three to a row.
SINGLE_ROW_LIMIT = 3
PAIRED_COUNT = 4
WIDE_ROW = 3
# The soft divider ``format_message`` puts under a title; a rich heading needs none.
DIVIDER_CHARS = frozenset("━─\u200f\u200e ")


@dataclass(frozen=True, slots=True)
class ViewOption:
    label: str
    callback_data: str
    active: bool = False


def _row_size(count: int) -> int:
    if count <= SINGLE_ROW_LIMIT:
        return max(count, 1)
    return 2 if count == PAIRED_COUNT else WIDE_ROW


def _rows(options: Sequence[ViewOption]) -> list[Sequence[ViewOption]]:
    step = _row_size(len(options))
    return [options[i : i + step] for i in range(0, len(options), step)]


def rich_switch(options: Sequence[ViewOption]) -> list[InputRichBlockButtons]:
    """The options as rows of rich-message buttons, to place under the title."""
    return [
        InputRichBlockButtons(
            buttons=[
                RichMessageButton(
                    text=option.label, callback_data=option.callback_data, style=ACTIVE_STYLE if option.active else None
                )
                for option in row
            ],
            align="center",
        )
        for row in _rows(options)
    ]


def keyboard_switch(options: Sequence[ViewOption]) -> list[list[InlineKeyboardButton]]:
    """The same options as keyboard rows, for the plain-text version of the screen."""
    return [
        [
            InlineKeyboardButton(
                text=f"{ACTIVE_MARK}{option.label}" if option.active else option.label,
                callback_data=option.callback_data,
                style=ACTIVE_STYLE if option.active else None,
            )
            for option in row
        ]
        for row in _rows(options)
    ]


def with_keyboard_switch(markup: InlineKeyboardMarkup, options: Sequence[ViewOption]) -> InlineKeyboardMarkup:
    """``markup`` with the options on top: the keyboard the text version of the screen needs."""
    return InlineKeyboardMarkup(inline_keyboard=[*keyboard_switch(options), *markup.inline_keyboard])


def html_screen_rich(text: str, options: Sequence[ViewOption]) -> InputRichMessage:
    """A screen built as Telegram HTML, as a rich message: its first line the title, the options under it,
    then each remaining line as a paragraph. Tags are dropped and premium emoji kept."""
    lines = [line for line in text.split("\n") if line.strip() and not set(line) <= DIVIDER_CHARS]
    heading, rest = (lines[0], lines[1:]) if lines else ("", [])
    blocks: list[InputRichBlockSectionHeading | InputRichBlockButtons | InputRichBlockParagraph] = [
        InputRichBlockSectionHeading(text=html_rich_pieces(heading), size=TITLE_SIZE),
        *rich_switch(options),
    ]
    blocks.extend(InputRichBlockParagraph(text=pieces) for pieces in map(html_rich_pieces, rest) if pieces)
    return InputRichMessage(blocks=blocks, is_rtl=True, skip_entity_detection=True)
