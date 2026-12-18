"""Staff notices that clear themselves, and a red button to delete one by hand.

An informational notice (a new member, a daily report) needs no answer, so the chat's next
interaction deletes it with the other temporary messages (``reminder_messages``). Every notice
that stays also gets a red «حذف پیام» button under it, so staff can remove it themselves.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.services.notice_links import NOTICE_CLOSE_CALLBACK

DELETE_NOTICE_LABEL = "🗑 حذف پیام"

_delete_button_withheld: ContextVar[bool] = ContextVar("delete_button_withheld", default=False)


@contextmanager
def withholding_delete_button() -> Iterator[None]:
    """Messages sent inside this block get no automatic delete button (a payment card under review)."""
    token = _delete_button_withheld.set(True)
    try:
        yield
    finally:
        _delete_button_withheld.reset(token)


def is_delete_button_withheld() -> bool:
    return _delete_button_withheld.get()


def with_delete_button(markup: InlineKeyboardMarkup | None) -> InlineKeyboardMarkup:
    """``markup`` with a red delete row at the bottom; added once however often it is applied."""
    rows = [list(row) for row in markup.inline_keyboard] if markup is not None else []
    if any(button.callback_data == NOTICE_CLOSE_CALLBACK for row in rows for button in row):
        return InlineKeyboardMarkup(inline_keyboard=rows)
    rows.append([InlineKeyboardButton(text=DELETE_NOTICE_LABEL, callback_data=NOTICE_CLOSE_CALLBACK, style="danger")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def remember_for_cleanup(bot: Bot, sent: list[Message]) -> None:
    """The next interaction in each chat deletes these notices."""
    # reminder_messages imports replaceable_notices, which sends reports through this module.
    from app.services.reminder_messages import remember_reminder

    for message in sent:
        remember_reminder(bot, message)
