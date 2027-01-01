"""Telegram HTML as the blocks of a rich message, so a staff text looks the same in both.

Rich messages carry no HTML: bold, links and quotes are objects. The input is a finished HTML text
(placeholders filled, values escaped), so a value can never become a tag here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

from aiogram.types import (
    InputRichBlockBlockQuotation,
    InputRichBlockExpandableBlockQuotation,
    InputRichBlockParagraph,
    InputRichBlockPreformatted,
    RichTextBold,
    RichTextCode,
    RichTextCustomEmoji,
    RichTextItalic,
    RichTextSpoiler,
    RichTextStrikethrough,
    RichTextUnderline,
    RichTextUrl,
)

from app.services.telegram_html import sendable_html

# Starts a line right to left: a line opening with «QR», a link or a Latin word was laid out left to right.
RTL_MARK = "\u200f"
_BLANK = f"{RTL_MARK} \n"

_INLINE_STYLES: dict[str, Callable[..., Any]] = {
    "b": RichTextBold, "strong": RichTextBold,
    "i": RichTextItalic, "em": RichTextItalic,
    "u": RichTextUnderline, "ins": RichTextUnderline,
    "s": RichTextStrikethrough, "strike": RichTextStrikethrough, "del": RichTextStrikethrough,
    "tg-spoiler": RichTextSpoiler, "span": RichTextSpoiler,
    "code": RichTextCode,
}
_BLOCK_TAGS = frozenset({"blockquote", "pre"})


@dataclass(slots=True)
class _Frame:
    """One open tag and the pieces collected inside it."""

    tag: str = ""
    attrs: dict[str, str | None] = field(default_factory=dict)
    pieces: list[Any] = field(default_factory=list)

    def add(self, piece: Any) -> None:
        if isinstance(piece, str) and self.pieces and isinstance(self.pieces[-1], str):
            self.pieces[-1] += piece
        elif piece != "":
            self.pieces.append(piece)

    def plain(self) -> str:
        return "".join(piece if isinstance(piece, str) else _plain(piece) for piece in self.pieces)

    def content(self) -> Any:
        return self.pieces[0] if len(self.pieces) == 1 else self.pieces


def _plain(piece: Any) -> str:
    """The text of one rich piece, its formatting dropped."""
    if isinstance(piece, str):
        return piece
    if isinstance(piece, list):
        return "".join(_plain(part) for part in piece)
    if isinstance(piece, RichTextCustomEmoji):
        return piece.alternative_text
    return _plain(getattr(piece, "text", ""))


class _BlockParser(HTMLParser):
    """Builds the blocks of a balanced Telegram-HTML text (see ``sendable_html``)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[Any] = []
        self._stack: list[_Frame] = [_Frame()]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _BLOCK_TAGS and len(self._stack) == 1:
            self._end_paragraph()
        self._stack.append(_Frame(tag=tag, attrs=dict(attrs)))

    def handle_endtag(self, tag: str) -> None:
        if len(self._stack) == 1 or self._stack[-1].tag != tag:
            return
        frame = self._stack.pop()
        if not frame.pieces:
            return
        if tag in _BLOCK_TAGS and len(self._stack) == 1:
            self.blocks.append(_block(frame))
            return
        for piece in _inline(frame):
            self._stack[-1].add(piece)

    def handle_data(self, data: str) -> None:
        self._stack[-1].add(data)

    def finish(self) -> list[Any]:
        self.close()
        self._end_paragraph()
        return self.blocks

    def _end_paragraph(self) -> None:
        frame = self._stack[0]
        self._stack[0] = _Frame()
        pieces = frame.pieces
        # A block stands on its own line, so the line break beside it would leave an empty one.
        if pieces and isinstance(pieces[0], str) and self.blocks:
            pieces[0] = pieces[0].removeprefix("\n")
        if pieces and isinstance(pieces[-1], str):
            pieces[-1] = pieces[-1].rstrip(_BLANK)
        frame.pieces = [piece for piece in pieces if piece != ""]
        if frame.plain().strip(_BLANK):
            self.blocks.append(InputRichBlockParagraph(text=frame.content()))


def _block(frame: _Frame) -> Any:
    if frame.tag == "pre":
        return InputRichBlockPreformatted(text=frame.plain())
    kind = InputRichBlockExpandableBlockQuotation if "expandable" in frame.attrs else InputRichBlockBlockQuotation
    return kind(blocks=[InputRichBlockParagraph(text=frame.content())])


def _inline(frame: _Frame) -> list[Any]:
    """The piece an inline tag makes; the bare text when the tag cannot be drawn in a rich message."""
    if frame.tag == "tg-emoji":
        emoji_id = frame.attrs.get("emoji-id") or ""
        text = frame.plain()
        return [RichTextCustomEmoji(custom_emoji_id=emoji_id, alternative_text=text)] if emoji_id.isdigit() else [text]
    if frame.tag == "a" and frame.attrs.get("href"):
        return [RichTextUrl(text=frame.content(), url=frame.attrs["href"])]
    style = _INLINE_STYLES.get(frame.tag)
    return [style(text=frame.content())] if style else frame.pieces


def html_rich_blocks(markup: str | None) -> list[Any]:
    """A finished Telegram-HTML text as rich blocks: paragraphs, quotes and code, with their formatting."""
    text = sendable_html(markup).strip()
    if not text:
        return []
    parser = _BlockParser()
    parser.feed(right_to_left_lines(text))
    return parser.finish()


def right_to_left_lines(text: str) -> str:
    """Start every line with text right to left."""
    return "\n".join(f"{RTL_MARK}{line}" if line.strip() else line for line in text.split("\n"))
