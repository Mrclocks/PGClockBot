"""The «کاربران / نمایندگان» tabs of the admin's plans screen.

The plans overview is built as Telegram HTML; the rich version lays the same lines out with the two
audience tabs under the title, and the text version gets them as its first keyboard row instead.
A tab opens the first page of that audience's plans through the existing audience callback.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup, InputRichMessage

from app.bot.view_switch import ViewOption, html_screen_rich, with_keyboard_switch

AUDIENCE_CALLBACK = "nv:adm:plans:aud:"
AUDIENCE_TABS: tuple[tuple[str, str], ...] = (("users", "کاربران"), ("resellers", "نمایندگان"))


def audience_options(current: str) -> list[ViewOption]:
    return [
        ViewOption(label=label, callback_data=f"{AUDIENCE_CALLBACK}{audience}", active=audience == current)
        for audience, label in AUDIENCE_TABS
    ]


def plans_overview_rich(text: str, current: str) -> InputRichMessage:
    return html_screen_rich(text, audience_options(current))


def plans_overview_text_keyboard(markup: InlineKeyboardMarkup, current: str) -> InlineKeyboardMarkup:
    """The keyboard of the text version: the tabs as its first row, marked «✓» for the open audience."""
    return with_keyboard_switch(markup, audience_options(current))
