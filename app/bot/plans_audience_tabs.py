"""The «کاربران / نمایندگان» tabs of the admin's plans screen.

The plans overview is built as Telegram HTML; the rich version lays the same lines out with the two
audience tabs under the title, and the text version gets them as its first keyboard row instead.
A tab opens the first page of that audience's plans through the existing audience callback.

A shop's bot has the same tabs over «کاربران» and «زیرمجموعه‌ها» for a representative that sells to both.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup, InputRichMessage

from app.bot.sub_representative_entries import PACKAGES_CALLBACK
from app.bot.view_switch import ViewOption, html_screen_rich, with_keyboard_switch

AUDIENCE_CALLBACK = "nv:adm:plans:aud:"
AUDIENCE_TABS: tuple[tuple[str, str], ...] = (("users", "کاربران"), ("resellers", "نمایندگان"))
SHOP_PLANS_CALLBACK = "res:plans"
SHOP_AUDIENCE_TABS: tuple[tuple[str, str], ...] = ((SHOP_PLANS_CALLBACK, "کاربران"), (PACKAGES_CALLBACK, "زیرمجموعه‌ها"))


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


def shop_plans_keyboard(markup: InlineKeyboardMarkup, current: str) -> InlineKeyboardMarkup:
    """The keyboard of one of a representative's two plan lists, with the tabs on top; ``current`` is its callback."""
    return with_keyboard_switch(markup, [
        ViewOption(label=label, callback_data=callback, active=callback == current) for callback, label in SHOP_AUDIENCE_TABS
    ])
