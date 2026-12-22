"""The bot's PasarGuard users list: title, page line, sort buttons inside the rich message, pager.

A page callback is ``adm:pg:users:p:<page>`` for the default order and ``adm:pg:users:p:<page>:<sort>``
for another, so the buttons of older messages keep opening their page in the default order.
"""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputRichBlockParagraph,
    InputRichBlockSectionHeading,
    InputRichMessage,
)

from app.bot.view_switch import ViewOption, rich_switch, with_keyboard_switch
from app.services.formatting import format_message
from app.services.pg_user_sort import DEFAULT_SORT, PG_USER_SORT_OPTIONS, parse_pg_user_sort
from app.services.rich_report import TITLE_SIZE

PAGE_PREFIX = "adm:pg:users:p:"
PAGE_PATTERN = re.compile(r"^adm:pg:users:p:(\d{1,6})(?::([a-z]))?$")
TITLE = "👥 کاربران پاسارگارد"
CLEAR_SEARCH = InlineKeyboardButton(text="🧹 پاک کردن جستجو و فیلتر", callback_data="adm:pg:users:clear")
ROW_COLUMNS = 2


@dataclass(frozen=True, slots=True)
class PgUsersPage:
    """One page as the panel answered it; ``total`` is None when the panel gave no count."""

    page: int
    page_size: int
    count_on_page: int
    total: int | None
    query: str | None
    sort: str
    # What the list is filtered by, in words.
    filter_text: str = ""

    @property
    def has_next(self) -> bool:
        if self.total is not None:
            return (self.page + 1) * self.page_size < self.total
        return self.count_on_page >= self.page_size

    @property
    def label(self) -> str:
        if self.total is None:
            return f"{self.page + 1}"
        return f"{self.page + 1}/{(max(self.total - 1, 0) // self.page_size) + 1}"


@dataclass(frozen=True, slots=True)
class PgUsersScreen:
    text: str
    rich: InputRichMessage
    markup: InlineKeyboardMarkup
    text_markup: InlineKeyboardMarkup


def page_callback(page: int, sort: str) -> str:
    base = f"{PAGE_PREFIX}{max(0, int(page))}"
    return base if sort == DEFAULT_SORT else f"{base}:{sort}"


def parse_page_callback(data: str | None) -> tuple[int, str] | None:
    """``(page, sort)`` of a page callback, or None when it is malformed."""
    match = PAGE_PATTERN.match(data or "")
    if match is None:
        return None
    return int(match.group(1)), parse_pg_user_sort(match.group(2))


def sort_options(current: str) -> list[ViewOption]:
    """A new order starts again from the first page."""
    return [
        ViewOption(label=option.label, callback_data=page_callback(0, option.code), active=option.code == current)
        for option in PG_USER_SORT_OPTIONS
    ]


def _summary(page: PgUsersPage, *, html_text: bool) -> str:
    bits = [f"صفحه {page.label}"]
    if page.total is not None:
        bits.append(f"جمع: {page.total}")
    if page.query:
        bits.append(f"جستجو: <code>{html.escape(page.query)}</code>" if html_text else f"جستجو: {page.query}")
    if page.filter_text:
        bits.append(f"فیلتر: {html.escape(page.filter_text) if html_text else page.filter_text}")
    return " · ".join(bits)


def _note(page: PgUsersPage) -> str:
    if not page.count_on_page:
        return "کاربری یافت نشد."
    return f"{page.count_on_page} کاربر در این صفحه — برای جزئیات انتخاب کنید."


def _keyboard(
    page: PgUsersPage, buttons: Sequence[InlineKeyboardButton], back: InlineKeyboardButton,
    actions: Sequence[InlineKeyboardButton], tools: Sequence[InlineKeyboardButton],
) -> InlineKeyboardMarkup:
    rows = [list(actions)] if actions else []
    rows += [list(buttons[i : i + ROW_COLUMNS]) for i in range(0, len(buttons), ROW_COLUMNS)]
    pager: list[InlineKeyboardButton] = []
    if page.page > 0:
        pager.append(InlineKeyboardButton(text="◀️ قبل", callback_data=page_callback(page.page - 1, page.sort)))
    if page.has_next:
        pager.append(InlineKeyboardButton(text="بعد ▶️", callback_data=page_callback(page.page + 1, page.sort)))
    if pager:
        rows.append(pager)
    if page.query or page.filter_text:
        rows.append([CLEAR_SEARCH])
    if tools:
        rows.append(list(tools))
    rows.append([back])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def pg_users_screen(
    page: PgUsersPage, buttons: Sequence[InlineKeyboardButton], *, back: InlineKeyboardButton,
    actions: Sequence[InlineKeyboardButton] = (), tools: Sequence[InlineKeyboardButton] = (),
) -> PgUsersScreen:
    """``actions`` stand above the users and ``tools`` under them.

    The page as a rich message with its sort buttons inside, and as text with them on the keyboard."""
    options = sort_options(page.sort)
    markup = _keyboard(page, buttons, back, actions, tools)
    rich = InputRichMessage(
        blocks=[
            InputRichBlockSectionHeading(text=TITLE, size=TITLE_SIZE),
            InputRichBlockParagraph(text=_summary(page, html_text=False)),
            *rich_switch(options),
            InputRichBlockParagraph(text=_note(page)),
        ],
        is_rtl=True,
        skip_entity_detection=True,
    )
    return PgUsersScreen(
        text=format_message(TITLE, f"{_summary(page, html_text=True)}\n\n{_note(page)}"),
        rich=rich,
        markup=markup,
        text_markup=with_keyboard_switch(markup, options),
    )
