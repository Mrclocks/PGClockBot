"""The support button: one look everywhere, the bot's own «پشتیبانی» from the main menu.

The label, premium emoji and colour come from the bot's settings (``btn_support`` and the
``support`` colour), so a support button under a notice or a screen looks exactly like the one
in the main menu. Buttons built without settings get the defaults; the outgoing-request rules
(``app/bot/chat_screen.py``) then dress every support button with the sending bot's settings.
"""
from __future__ import annotations

from collections.abc import Mapping

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.services.button_styles import style_kwargs
from app.services.notice_links import notice_open_data
from app.services.rich_text import button_display_text, button_icon_custom_emoji_id
from app.services.users import DEFAULT_SETTINGS

SUPPORT_HOME_CALLBACK = "nv:s:home"
SUPPORT_LABEL_KEY = "btn_support"
SUPPORT_STYLE_ID = "support"
SUPPORT_BUTTON_LABEL = button_display_text(DEFAULT_SETTINGS[SUPPORT_LABEL_KEY]).strip()
# These buttons sit under notices, so support opens in a panel under the notice instead of replacing it.
SUPPORT_NOTICE_CALLBACK = notice_open_data(SUPPORT_HOME_CALLBACK)
# Callbacks only a support button carries. The bare home callback is left out on purpose:
# a «بازگشت» from a support screen carries it too and must stay «بازگشت».
SUPPORT_CALLBACKS = frozenset({SUPPORT_NOTICE_CALLBACK, "support:home"})


def support_button(ui: Mapping[str, str] | None = None, *, callback_data: str = SUPPORT_NOTICE_CALLBACK) -> InlineKeyboardButton:
    """«پشتیبانی» with the label, premium emoji and colour of this bot's main-menu support button."""
    raw = str((ui or {}).get(SUPPORT_LABEL_KEY) or "")
    label = button_display_text(raw).strip() if raw else ""
    extra = dict(style_kwargs(dict(ui) if ui else None, SUPPORT_STYLE_ID))
    icon = button_icon_custom_emoji_id(raw) if raw else None
    if icon:
        extra["icon_custom_emoji_id"] = str(icon)
    return InlineKeyboardButton(text=label or SUPPORT_BUTTON_LABEL, callback_data=callback_data, **extra)


def is_support_button(button: InlineKeyboardButton) -> bool:
    """A support button built without settings, still in the default look.

    A support button staff put under a group message carries the same callback, but its label and
    colour are their choice, so only the untouched default button is dressed.
    """
    if button.callback_data not in SUPPORT_CALLBACKS:
        return False
    return button == support_button(callback_data=str(button.callback_data))


def with_configured_support(markup: InlineKeyboardMarkup, ui: Mapping[str, str] | None) -> InlineKeyboardMarkup:
    """``markup`` with every support button in this bot's look; the same object when it has none."""
    if not any(is_support_button(b) for row in markup.inline_keyboard for b in row):
        return markup
    rows = [
        [support_button(ui, callback_data=str(b.callback_data)) if is_support_button(b) else b for b in row]
        for row in markup.inline_keyboard
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def support_row(ui: Mapping[str, str] | None = None) -> list[InlineKeyboardButton]:
    return [support_button(ui)]


def support_markup(ui: Mapping[str, str] | None = None) -> InlineKeyboardMarkup:
    """A keyboard with only the support button (opens the support home of the bot the customer is in)."""
    return InlineKeyboardMarkup(inline_keyboard=[support_row(ui)])


def with_support_row(markup: InlineKeyboardMarkup | None) -> InlineKeyboardMarkup:
    """``markup`` plus a support row at the bottom, unless it already has the support button."""
    rows = [list(row) for row in markup.inline_keyboard] if markup else []
    if any(b.callback_data in (SUPPORT_HOME_CALLBACK, SUPPORT_NOTICE_CALLBACK) for row in rows for b in row):
        return InlineKeyboardMarkup(inline_keyboard=rows)
    rows.append(support_row())
    return InlineKeyboardMarkup(inline_keyboard=rows)
