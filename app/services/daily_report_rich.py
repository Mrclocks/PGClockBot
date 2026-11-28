"""Lay out a report as a Telegram rich message: a title, then a heading and a table per section.

The caller decides what goes in each section; this module only turns sections into rich blocks.
Rich blocks carry plain text that Telegram does not parse as markup, so text goes in unescaped
and a value can never become formatting or a link.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from aiogram.types import (
    InputRichBlockList,
    InputRichBlockListItem,
    InputRichBlockParagraph,
    InputRichBlockSectionHeading,
    InputRichBlockTable,
    InputRichMessage,
    RichBlockTableCell,
    RichTextBold,
)

TITLE_SIZE = 2
SECTION_SIZE = 4
EMPTY_VALUE = "—"


@dataclass(slots=True)
class RichSection:
    """One part of a report: an optional heading and paragraph, label/value rows, then free lines as a list."""

    heading: str | None = None
    text: str | None = None
    rows: list[tuple[str, str]] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    show_when_empty: bool = False


def build_rich_report(title: str, sections: list[RichSection]) -> InputRichMessage:
    """A right-to-left rich message with the title and every section that has content."""
    blocks: list[Any] = [InputRichBlockSectionHeading(text=title, size=TITLE_SIZE)]
    for section in sections:
        blocks.extend(_section_blocks(section))
    return InputRichMessage(blocks=blocks, is_rtl=True, skip_entity_detection=True)


def _section_blocks(section: RichSection) -> list[Any]:
    has_content = bool(section.text or section.rows or section.lines)
    if not has_content and not section.show_when_empty:
        return []
    blocks: list[Any] = []
    if section.heading:
        blocks.append(InputRichBlockSectionHeading(text=section.heading, size=SECTION_SIZE))
    if section.text:
        blocks.append(InputRichBlockParagraph(text=section.text))
    if section.rows:
        blocks.append(_table(section.rows))
    if section.lines:
        items = [InputRichBlockListItem(blocks=[InputRichBlockParagraph(text=line)]) for line in section.lines]
        blocks.append(InputRichBlockList(items=items))
    if not has_content:
        blocks.append(InputRichBlockParagraph(text=EMPTY_VALUE))
    return blocks


def _table(rows: list[tuple[str, str]]) -> InputRichBlockTable:
    cells = [
        [
            RichBlockTableCell(text=label, align="right", valign="middle"),
            RichBlockTableCell(text=RichTextBold(text=_display(value)), align="left", valign="middle"),
        ]
        for label, value in rows
    ]
    return InputRichBlockTable(cells=cells, is_striped=True, is_compact=True)


def _display(value: str) -> str:
    return value.strip() or EMPTY_VALUE
