"""Lay out a screen or report as a Telegram rich message: a title, then a heading and a table per section.

The caller decides what goes in each section; this module only turns sections into rich blocks.
Rich blocks carry plain text that Telegram does not parse as markup, so text goes in unescaped
and a value can never become formatting or a link. An empty table value shows as «—». Values
(numbers, amounts, dates) show Persian digits; labels and names stay as written, so a staff or
shop name keeps its own digits.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from aiogram.types import (
    CopyTextButton,
    InputRichBlockButtons,
    InputRichBlockFooter,
    InputRichBlockList,
    InputRichBlockListItem,
    InputRichBlockParagraph,
    InputRichBlockSectionHeading,
    InputRichBlockTable,
    InputRichMessage,
    RichBlockTableCell,
    RichMessageButton,
    RichTextBold,
    RichTextCode,
)

from app.services.numbers import to_fa_digits

TITLE_SIZE = 2
SECTION_SIZE = 4
EMPTY_VALUE = "—"
# Unicode left-to-right isolate and its closing mark: invisible, they only fix the reading order.
LTR_ISOLATE = "\u2066"
RTL_ISOLATE = "\u2067"
POP_ISOLATE = "\u2069"
LTR_MARK = "\u200e"
NO_BREAK_SPACE = "\u00a0"
# Telegram's CopyTextButton takes 1-256 characters.
COPY_TEXT_LIMIT = 256
COPY_BUTTON_PREFIX = "📋 کپی "
COPY_BUTTONS_PER_ROW = 2
# Every copy button is blue, so a reader knows it on sight in any card.
COPY_BUTTON_STYLE = "primary"
BUTTON_TEXT_LIMIT = 64


@dataclass(frozen=True, slots=True)
class Verbatim:
    """A table value shown exactly as written: a username, a plan or shop name, an error.

    ``code`` shows it as code and gives it a copy button under the card. ``ltr`` keeps a Latin value (a username) in its own left-to-right
    run, so a name that starts with a digit or holds «-» and «_» is not reordered inside the
    right-to-left message. Plain values get Persian digits; these never do.
    """

    text: str
    code: bool = False
    ltr: bool = False


RichValue = str | Verbatim


@dataclass(frozen=True, slots=True)
class CopyItem:
    """A value the reader copies (an id, a username, an address) and the name its copy button shows."""

    label: str
    value: str


@dataclass(slots=True)
class RichGrid:
    """A table with a header row; the first column names each row, the rest are values.

    Columns in ``text_columns`` are shown as written (names, descriptions); every other
    cell is a value and shows Persian digits.
    """

    header: list[str]
    rows: list[list[str]]
    text_columns: frozenset[int] = frozenset({0})


@dataclass(slots=True)
class RichSection:
    """One part of a report: an optional heading and paragraph, label/value rows, a grid, then free lines."""

    heading: str | None = None
    text: str | None = None
    rows: list[tuple[str | list[Any], RichValue]] = field(default_factory=list)
    grid: RichGrid | None = None
    lines: list[str] = field(default_factory=list)
    show_when_empty: bool = False


def build_rich_report(
    title: str,
    sections: list[RichSection],
    *,
    footer: Any = None,
    controls: Sequence[InputRichBlockButtons] = (),
) -> InputRichMessage:
    """A right-to-left rich message with the title, every section that has content, and an optional footer.

    ``controls`` (tabs or sort buttons) go right under the title, above the content they switch.

    Back-to-back sections that hold only label/value rows share one table, each heading a full-width
    row in it: Telegram sizes every table on its own, so separate tables would not line up.
    """
    blocks: list[Any] = [InputRichBlockSectionHeading(text=title, size=TITLE_SIZE), *controls]
    shared_rows: list[list[RichBlockTableCell]] = []
    for section in sections:
        if _rows_only(section):
            shared_rows.extend(_table_rows(section))
            continue
        if shared_rows:
            blocks.append(_table(shared_rows))
            shared_rows = []
        blocks.extend(_section_blocks(section))
    if shared_rows:
        blocks.append(_table(shared_rows))
    blocks.extend(copy_button_rows(_copy_items(sections)))
    if footer:
        blocks.append(InputRichBlockFooter(text=footer))
    return InputRichMessage(blocks=blocks, is_rtl=True, skip_entity_detection=True)


def fits_copy_text(text: str) -> bool:
    """Whether Telegram's copy button can hold ``text``."""
    return 0 < len(text) <= COPY_TEXT_LIMIT


def copy_button_rows(items: Sequence[CopyItem]) -> list[InputRichBlockButtons]:
    """Copy buttons for ``items``, two to a row, in the card under its content.

    Code text in a rich message is only drawn monowidth; whether a tap copies it is up to the app
    (Android copies it in a paragraph, iPhone does not, and neither does inside a table). A copy
    button copies on every app, so each value the reader copies gets one. An empty value, a repeated
    one and one longer than Telegram's copy limit get none.
    """
    buttons: list[RichMessageButton] = []
    seen: set[str] = set()
    for item in items:
        value = item.value.strip()
        if value == EMPTY_VALUE or value in seen or not fits_copy_text(value):
            continue
        seen.add(value)
        text = f"{COPY_BUTTON_PREFIX}{item.label.strip()}"[:BUTTON_TEXT_LIMIT]
        buttons.append(RichMessageButton(text=text, style=COPY_BUTTON_STYLE, copy_text=CopyTextButton(text=value)))
    step = COPY_BUTTONS_PER_ROW
    return [InputRichBlockButtons(buttons=buttons[i : i + step], align="center") for i in range(0, len(buttons), step)]


def plain_label(label: str | list[Any]) -> str:
    """A row label without its leading emoji, to name a copy button: «🆔 آیدی تلگرام» → «آیدی تلگرام»."""
    text = label if isinstance(label, str) else "".join(piece for piece in label if isinstance(piece, str))
    words = text.split()
    while words and not any(ch.isalnum() for ch in words[0]):
        words.pop(0)
    return " ".join(words)


def _copy_items(sections: Sequence[RichSection]) -> list[CopyItem]:
    """The code values of every section; a label used in several sections is told apart by its heading."""
    found = [
        (plain_label(label), section.heading, value.text)
        for section in sections
        for label, value in section.rows
        if isinstance(value, Verbatim) and value.code
    ]
    counts: dict[str, int] = {}
    for label, _, _ in found:
        counts[label] = counts.get(label, 0) + 1
    return [
        CopyItem(f"{label} {heading}" if counts[label] > 1 and heading else label, value)
        for label, heading, value in found
    ]


def _rows_only(section: RichSection) -> bool:
    return bool(section.rows) and not (section.text or section.grid or section.lines)


def _table_rows(section: RichSection) -> list[list[RichBlockTableCell]]:
    rows = [_key_value_row(label, value) for label, value in section.rows]
    if section.heading:
        heading = RichBlockTableCell(
            text=RichTextBold(text=section.heading), align="right", valign="middle", is_header=True, colspan=2
        )
        rows.insert(0, [heading])
    return rows


def _key_value_row(label: str | list[Any], value: RichValue) -> list[RichBlockTableCell]:
    if isinstance(label, list):
        label_cell = RichBlockTableCell(text=label or EMPTY_VALUE, align="right", valign="middle")
    else:
        label_cell = _cell(label, align="right")
    return [label_cell, _cell(value, align="left", bold=True, fa_digits=True)]


def _table(rows: list[list[RichBlockTableCell]]) -> InputRichBlockTable:
    return InputRichBlockTable(cells=rows, is_striped=True, is_compact=True)


def key_value_table(rows: Sequence[tuple[str | list[Any], RichValue]]) -> InputRichBlockTable:
    """Two columns: the label on the right, the bold value on the left.

    A label may be rich-text pieces (an edited label with premium emoji); it is shown as given.
    """
    return _table([_key_value_row(label, value) for label, value in rows])


def edge_aligned_table(rows: Sequence[tuple[str | list[Any], RichValue]]) -> InputRichBlockTable:
    """Like ``key_value_table``, with each label on one line at the right and each value at the left.

    Telegram lays a cell out by the direction of its own text, so a Persian value or a date sat
    against its label and a long value squeezed the label onto two lines. A left-to-right mark
    pins the value to the left edge; the value itself is isolated so it keeps its reading order.
    """
    return key_value_table([(_unbroken(label), _left_edge(value)) for label, value in rows])


def _unbroken(label: str | list[Any]) -> str | list[Any]:
    return label.replace(" ", NO_BREAK_SPACE) if isinstance(label, str) else label


def _left_edge(value: RichValue) -> RichValue:
    if isinstance(value, Verbatim):
        text = value.text.strip()
        if not text:
            return value
        isolate = LTR_ISOLATE if value.ltr else RTL_ISOLATE
        return Verbatim(f"{LTR_MARK}{isolate}{text}{POP_ISOLATE}", code=value.code)
    shown = str(value).strip()
    return f"{LTR_MARK}{RTL_ISOLATE}{shown}{POP_ISOLATE}" if shown else value


def grid_table(grid: RichGrid) -> InputRichBlockTable:
    """The header row over the data rows; values are centred under their column."""
    head = [_cell(text, align="center", header=True, fa_digits=True) for text in grid.header]
    body = [[_grid_cell(grid, index, value) for index, value in enumerate(row)] for row in grid.rows]
    return InputRichBlockTable(cells=[head, *body], is_striped=True, is_compact=True, is_bordered=True)


def _section_blocks(section: RichSection) -> list[Any]:
    has_grid = section.grid is not None and bool(section.grid.rows)
    has_content = bool(section.text or section.rows or has_grid or section.lines)
    if not has_content and not section.show_when_empty:
        return []
    blocks: list[Any] = []
    if section.heading:
        blocks.append(InputRichBlockSectionHeading(text=section.heading, size=SECTION_SIZE))
    if section.text:
        blocks.append(InputRichBlockParagraph(text=section.text))
    if section.rows:
        blocks.append(key_value_table(section.rows))
    if has_grid and section.grid is not None:
        blocks.append(grid_table(section.grid))
    if section.lines:
        items = [InputRichBlockListItem(blocks=[InputRichBlockParagraph(text=line)]) for line in section.lines]
        blocks.append(InputRichBlockList(items=items))
    if not has_content:
        blocks.append(InputRichBlockParagraph(text=EMPTY_VALUE))
    return blocks


def _grid_cell(grid: RichGrid, index: int, value: str) -> RichBlockTableCell:
    if index == 0:
        return _cell(value, align="right", fa_digits=index not in grid.text_columns)
    is_value = index not in grid.text_columns
    return _cell(value, align="center", bold=is_value, fa_digits=is_value)


def _verbatim_cell(value: Verbatim, *, align: str) -> RichBlockTableCell:
    shown = value.text.strip() or EMPTY_VALUE
    if value.ltr and shown != EMPTY_VALUE:
        shown = f"{LTR_ISOLATE}{shown}{POP_ISOLATE}"
    content: Any = RichTextCode(text=shown) if value.code and shown != EMPTY_VALUE else shown
    return RichBlockTableCell(text=content, align=align, valign="middle")


def _cell(
    text: RichValue, *, align: str, bold: bool = False, header: bool = False, fa_digits: bool = False
) -> RichBlockTableCell:
    if isinstance(text, Verbatim):
        return _verbatim_cell(text, align=align)
    shown = str(text).strip()
    if fa_digits:
        shown = to_fa_digits(shown)
    if header and not shown:
        # The corner over the row names stays blank.
        return RichBlockTableCell(align=align, valign="middle", is_header=True)
    shown = shown or EMPTY_VALUE
    return RichBlockTableCell(
        text=RichTextBold(text=shown) if bold else shown,
        align=align,
        valign="middle",
        is_header=True if header else None,
    )
