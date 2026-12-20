"""The frame of a sorted staff list in the bot: title, page line, sort buttons, pager.

The admin's and a shop's customer lists and the admin's resellers list share it, so they read and
sort the same way. Each list builds its own row buttons and passes them in with its sort choices.
A list callback is ``<base>:<sort>:<page>``; an older ``<base>:<page>`` keeps working and opens the
default order.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputRichBlockParagraph,
    InputRichBlockSectionHeading,
    InputRichMessage,
)

from app.bot.view_switch import ViewOption, rich_switch, with_keyboard_switch
from app.services.customer_list import SORT_OPTIONS, SortOption, parse_sort
from app.services.numbers import to_fa_digits
from app.services.rich_report import TITLE_SIZE

ADMIN_LIST = "adm:users:list"
SHOP_LIST = "res:users"
LEGEND = "🔔 اعلان · ⏰ انقضا · 📉 حجم کم"
PREVIOUS_TEXT = "◀️ قبل"
NEXT_TEXT = "بعد ▶️"
ROW_COLUMNS = 2


class SortedPage(Protocol):
    """What the frame needs from a page; each list service returns its own page type."""

    @property
    def index(self) -> int: ...

    @property
    def count(self) -> int: ...

    @property
    def total(self) -> int: ...

    @property
    def sort(self) -> str: ...


@dataclass(frozen=True, slots=True)
class CustomerListScreen:
    text: str
    rich: InputRichMessage
    markup: InlineKeyboardMarkup
    text_markup: InlineKeyboardMarkup


def list_callback(base: str, sort: str, page: int) -> str:
    return f"{base}:{sort}:{max(0, int(page))}"


def parse_list_callback(
    data: str | None, base: str, *, parse: Callable[[Any], str] = parse_sort
) -> tuple[str, int]:
    """``(sort, page)`` of a list callback; anything malformed opens the first page in the default order."""
    rest = (data or "").removeprefix(f"{base}:")
    parts = rest.split(":") if rest != (data or "") else []
    raw_page = parts[-1] if parts else ""
    page = int(raw_page) if raw_page.isdigit() else 0
    sort = parse(parts[0]) if len(parts) == 2 else parse(None)
    return sort, page


def sort_options(base: str, current: str, choices: Sequence[SortOption] = SORT_OPTIONS) -> list[ViewOption]:
    """A new order starts again from the first page."""
    return [
        ViewOption(label=option.label, callback_data=list_callback(base, option.code, 0), active=option.code == current)
        for option in choices
    ]


def _page_line(page: SortedPage) -> str:
    return to_fa_digits(f"صفحه {page.index + 1} از {page.count} · {page.total} نفر")


def _pager(page: SortedPage, base: str) -> list[InlineKeyboardButton]:
    row: list[InlineKeyboardButton] = []
    if page.index > 0:
        row.append(InlineKeyboardButton(text=PREVIOUS_TEXT, callback_data=list_callback(base, page.sort, page.index - 1)))
    if page.index < page.count - 1:
        row.append(InlineKeyboardButton(text=NEXT_TEXT, callback_data=list_callback(base, page.sort, page.index + 1)))
    return row


def _keyboard(
    buttons: Sequence[InlineKeyboardButton], pager: list[InlineKeyboardButton], tail: Sequence[list[InlineKeyboardButton]]
) -> InlineKeyboardMarkup:
    rows = [list(buttons[i : i + ROW_COLUMNS]) for i in range(0, len(buttons), ROW_COLUMNS)]
    if pager:
        rows.append(pager)
    return InlineKeyboardMarkup(inline_keyboard=[*rows, *tail])


def customer_list_screen(
    *,
    title: str,
    page: SortedPage,
    base: str,
    buttons: Sequence[InlineKeyboardButton],
    tail: Sequence[list[InlineKeyboardButton]] = (),
    empty_text: str,
    choices: Sequence[SortOption] = SORT_OPTIONS,
    legend: str = LEGEND,
) -> CustomerListScreen:
    """The list as a rich message with its sort buttons inside, and as text with them on the keyboard."""
    options = sort_options(base, page.sort, choices)
    page_line = _page_line(page)
    blocks = [
        InputRichBlockSectionHeading(text=title, size=TITLE_SIZE),
        InputRichBlockParagraph(text=page_line),
        *rich_switch(options),
        InputRichBlockParagraph(text=legend if buttons else empty_text),
    ]
    text = f"<b>{title}</b>\n{page_line}\n<i>{legend}</i>"
    if not buttons:
        text += f"\n\n{empty_text}"
    markup = _keyboard(buttons, _pager(page, base), tail)
    return CustomerListScreen(
        text=text,
        rich=InputRichMessage(blocks=blocks, is_rtl=True, skip_entity_detection=True),
        markup=markup,
        text_markup=with_keyboard_switch(markup, options),
    )
