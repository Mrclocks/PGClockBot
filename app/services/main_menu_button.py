"""Ensure messages and notices without a back button carry a «🏠 منوی اصلی» button.

Any private-chat message or notice that does not already offer a way out (back, cancel, close,
home, or the approve / reject buttons of a review card) gets a bottom row with ``MAIN_MENU_CALLBACK`` so customers can restart the main menu and
admins can jump straight to the admin/shop panel. When a notice also carries the red delete button
(``DELETE_NOTICE_LABEL`` / ``NOTICE_CLOSE_CALLBACK``), the main-menu row is inserted right above it
so the red delete button stays at the very bottom.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.services.notice_cleanup import DELETE_NOTICE_LABEL
from app.services.notice_links import NOTICE_CLOSE_CALLBACK

MAIN_MENU_CALLBACK = "menu:main"
# The same exit on a record (a delivery, a payment result): it opens the menu and leaves the record.
MAIN_MENU_KEEP_CALLBACK = "menu:main:k"
MAIN_MENU_CALLBACKS = frozenset({MAIN_MENU_CALLBACK, MAIN_MENU_KEEP_CALLBACK})
MAIN_MENU_LABEL = "🏠 منوی اصلی"

_suppress_main_menu: ContextVar[bool] = ContextVar("suppress_main_menu", default=False)

# Callbacks that already act as a back/home/cancel exit or an entry gate.
_EXIT_CALLBACKS: frozenset[str] = frozenset({
    "menu:home",
    MAIN_MENU_CALLBACK,
    MAIN_MENU_KEEP_CALLBACK,
    "nv:adm:home",
    "nv:adm:close",
    "nv:res:home",
    "forcejoin:check",
})
_EXIT_PREFIXES: tuple[str, ...] = (
    "inp:cancel:",
    "payrev:nx:",
    "eapx:",
)
# Whole labels (emoji and punctuation around them ignored) that mean "leave this screen". A label that only
# contains one of these words, such as «بستن بدون بازگشت وجه» or «ابطال و بازگشت وجه», is an action, not an exit.
_EXIT_LABELS: frozenset[str] = frozenset({
    "بازگشت",
    "برگشت",
    "منوی اصلی",
    "انصراف",
    "بستن",
    "لغو",
})
_EXIT_LABEL_PREFIXES: tuple[str, ...] = (
    "بازگشت به ",
    "برگشت به ",
)
# A review card (approve / reject, confirm / decline) is answered by its own buttons.
_DECISION_CALLBACK = re.compile(r":(?:ok|no)(?::|$)")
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


def has_decision_button(markup: InlineKeyboardMarkup) -> bool:
    """True for a review card (approve / reject): its own buttons answer it, so it gets no extra exit."""
    return any(_DECISION_CALLBACK.search(button.callback_data or "") for row in markup.inline_keyboard for button in row)


def normalized_label(text: str | None) -> str:
    """``text`` without the emoji, punctuation and spaces around its words."""
    chars = (text or "").strip()
    start, end = 0, len(chars)
    while start < end and not chars[start].isalpha():
        start += 1
    while end > start and not chars[end - 1].isalpha():
        end -= 1
    return chars[start:end]


def _is_exit_label(text: str | None, back_labels: frozenset[str]) -> bool:
    label = normalized_label(text)
    if not label:
        return False
    return label in _EXIT_LABELS or label in back_labels or label.startswith(_EXIT_LABEL_PREFIXES)


def _is_exit_button(button: InlineKeyboardButton, back_labels: frozenset[str]) -> bool:
    data = button.callback_data or ""
    if data == NOTICE_CLOSE_CALLBACK and button.text == DELETE_NOTICE_LABEL:
        return False
    if data in _EXIT_CALLBACKS or data.startswith(_EXIT_PREFIXES) or _DECISION_CALLBACK.search(data):
        return True
    return _is_exit_label(button.text, back_labels)


def has_back_or_home_button(
    markup: InlineKeyboardMarkup | None, *, back_labels: Iterable[str] = ()
) -> bool:
    """True when ``markup`` already offers a way out: back, cancel, close, main menu, or a review decision.

    ``back_labels`` are this bot's configured «بازگشت» labels, which an admin may have renamed.
    """
    if markup is None:
        return False
    labels = frozenset(filter(None, (normalized_label(label) for label in back_labels)))
    return any(_is_exit_button(button, labels) for row in markup.inline_keyboard for button in row)


def main_menu_button(*, label: str = MAIN_MENU_LABEL, style: str | None = None, keep: bool = False) -> InlineKeyboardButton:
    """The «🏠 منوی اصلی» exit; ``label`` and ``style`` are this bot's configured home label and color."""
    data = MAIN_MENU_KEEP_CALLBACK if keep else MAIN_MENU_CALLBACK
    return InlineKeyboardButton(text=label, callback_data=data, style=style or None)


def is_main_menu_button(button: InlineKeyboardButton) -> bool:
    return button.callback_data in MAIN_MENU_CALLBACKS


def with_main_menu_button(
    markup: InlineKeyboardMarkup | None,
    *,
    back_labels: Iterable[str] = (),
    button: InlineKeyboardButton | None = None,
) -> InlineKeyboardMarkup:
    """Return ``markup`` with a «🏠 منوی اصلی» row unless it already has a way out.

    An empty inline keyboard is a deliberate "no buttons" (it clears a card's buttons) and is kept as it is.
    """
    if markup is not None and not markup.inline_keyboard:
        return markup
    if has_back_or_home_button(markup, back_labels=back_labels):
        return markup
    rows = [list(row) for row in markup.inline_keyboard] if markup is not None else []
    row = [button or main_menu_button()]
    if rows and _is_delete_row(rows[-1]):
        rows.insert(-1, row)
    else:
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)
