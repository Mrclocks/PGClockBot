"""Ensure messages and notices without a back button carry a «🏠 منوی اصلی» button.

Any private-chat message or notice that does not already offer a way back (back, cancel, close,
or home) gets a bottom row with ``MAIN_MENU_CALLBACK`` so customers can restart the main menu and
admins can jump straight to the admin/shop panel. When a notice also carries the red delete button
(``DELETE_NOTICE_LABEL`` / ``NOTICE_CLOSE_CALLBACK``), the main-menu row is inserted right above it
so the red delete button stays at the very bottom.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.services.notice_cleanup import DELETE_NOTICE_LABEL
from app.services.notice_links import NOTICE_CLOSE_CALLBACK

MAIN_MENU_CALLBACK = "menu:main"
MAIN_MENU_LABEL = "🏠 منوی اصلی"

_suppress_main_menu: ContextVar[bool] = ContextVar("suppress_main_menu", default=False)

# Callbacks that already act as a back/home/cancel exit or an entry gate.
_EXIT_CALLBACKS: frozenset[str] = frozenset({
    "menu:home",
    MAIN_MENU_CALLBACK,
    "nv:adm:home",
    "nv:adm:close",
    "nv:res:home",
    "forcejoin:check",
})
_EXIT_PREFIXES: tuple[str, ...] = (
    "inp:cancel:",
    "payrev:nx:",
    "terms:ok:",
    "eapx:",
)
_EXIT_LABEL_PARTS: tuple[str, ...] = (
    "بازگشت",
    "منوی اصلی",
    "انصراف",
    "بستن",
)
# Loading, closed, or chrome-only messages that must never get an extra button.
_TRANSIENT_TEXTS: frozenset[str] = frozenset({
    "بسته شد.",
    "⌨️",
    "·",
    "📱",
    "⬇️",
})


def is_main_menu_suppressed() -> bool:
    """True inside blocks that must send exact admin-authored markup (broadcasts, campaigns)."""
    return _suppress_main_menu.get()


@contextmanager
def suppress_main_menu() -> Iterator[None]:
    """Send messages inside this block without attaching «🏠 منوی اصلی»."""
    token = _suppress_main_menu.set(True)
    try:
        yield
    finally:
        _suppress_main_menu.reset(token)


def is_transient_text(text: str | None) -> bool:
    """True for empty, loading, closed, or filler-only messages."""
    cleaned = (text or "").strip()
    if not cleaned:
        return True
    return cleaned in _TRANSIENT_TEXTS or cleaned.startswith("⏳")


def _is_delete_row(row: list[InlineKeyboardButton]) -> bool:
    return (
        len(row) == 1
        and row[0].callback_data == NOTICE_CLOSE_CALLBACK
        and row[0].text == DELETE_NOTICE_LABEL
    )


def _is_exit_button(button: InlineKeyboardButton) -> bool:
    data = button.callback_data or ""
    if data in _EXIT_CALLBACKS or data.startswith(_EXIT_PREFIXES):
        return True
    text = button.text or ""
    if data == NOTICE_CLOSE_CALLBACK and text == DELETE_NOTICE_LABEL:
        return False
    return any(part in text for part in _EXIT_LABEL_PARTS)


def has_back_or_home_button(markup: InlineKeyboardMarkup | None) -> bool:
    """True when ``markup`` already includes a back, cancel, close, or main-menu button."""
    if markup is None:
        return False
    return any(_is_exit_button(button) for row in markup.inline_keyboard for button in row)


def main_menu_row() -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=MAIN_MENU_LABEL, callback_data=MAIN_MENU_CALLBACK)]


def with_main_menu_button(markup: InlineKeyboardMarkup | None) -> InlineKeyboardMarkup:
    """Return ``markup`` with a «🏠 منوی اصلی» row unless it already has a back/home exit."""
    if has_back_or_home_button(markup):
        return markup
    rows = [list(row) for row in markup.inline_keyboard] if markup is not None else []
    if rows and _is_delete_row(rows[-1]):
        rows.insert(-1, main_menu_row())
    else:
        rows.append(main_menu_row())
    return InlineKeyboardMarkup(inline_keyboard=rows)
