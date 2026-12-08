"""Render the editable bot texts of ``bot_texts``: HTML, a labelled row, rich text or a button.

A stored value is plain text or text packed with its premium emoji; a blank value means the
built-in wording. Stored text is always escaped (it is wording, not markup) and placeholder
values are escaped too, so a shop's text can never inject HTML.
"""

from __future__ import annotations

import html
from typing import Any

from aiogram.types import InlineKeyboardButton, MessageEntity, RichTextCustomEmoji

from app.services.bot_texts import TEXTS
from app.services.rich_text import (
    custom_emoji_html,
    first_custom_emoji_id,
    icon_heading_html,
    rich_plain_text,
    strip_custom_emoji_spans,
    unpack_rich_text,
    utf16_len,
)

RichPiece = str | RichTextCustomEmoji


def text_raw(ui: dict[str, str] | None, key: str) -> str:
    """The stored text (premium emoji packed in), or the built-in wording when it is blank."""
    raw = (ui or {}).get(key) or ""
    return raw if rich_plain_text(raw).strip() else TEXTS[key].default


def text_plain(ui: dict[str, str] | None, key: str, **values: Any) -> str:
    """The text without formatting, placeholders filled (for plain-text clients and previews)."""
    return _fill(rich_plain_text(text_raw(ui, key)).strip(), values, escape=False)


def text_html(ui: dict[str, str] | None, key: str, **values: Any) -> str:
    """The text as escaped Telegram HTML with premium emoji; placeholder values are escaped."""
    text, entities = unpack_rich_text(text_raw(ui, key))
    return _fill(custom_emoji_html(text, entities).strip(), values, escape=True)


def heading_html(ui: dict[str, str] | None, key: str, *, suffix: str = "", **values: Any) -> str:
    """«🛠 <b>words</b>»: a leading icon stays outside the bold part. ``suffix`` is escaped HTML."""
    return _fill(icon_heading_html(text_raw(ui, key), suffix=suffix), values, escape=True)


def label_row(ui: dict[str, str] | None, key: str, value: str, *, suffix: str = "") -> str:
    """One labelled row of an HTML card: the editable label, a colon, then ``value`` (HTML)."""
    return f"‏{heading_html(ui, key, suffix=f'{suffix}:')} {value}"


def text_rich(ui: dict[str, str] | None, key: str, **values: Any) -> list[RichPiece]:
    """The text as rich-message pieces: plain strings and premium emoji (rich text is never parsed)."""
    text, entities = unpack_rich_text(text_raw(ui, key))
    pieces: list[RichPiece] = []
    cursor = 0
    lead = len(text) - len(text.lstrip())
    body = text.strip()
    for start, end, emoji_id in _emoji_spans(text, entities, lead=lead, size=len(body)):
        if start > cursor:
            pieces.append(_fill(body[cursor:start], values, escape=False))
        pieces.append(RichTextCustomEmoji(custom_emoji_id=emoji_id, alternative_text=body[start:end]))
        cursor = end
    if cursor < len(body):
        pieces.append(_fill(body[cursor:], values, escape=False))
    return pieces


def button(ui: dict[str, str] | None, key: str, **fields: Any) -> InlineKeyboardButton:
    """An inline button whose premium emoji becomes the button's icon, as for every edited label."""
    raw = text_raw(ui, key)
    text, entities = unpack_rich_text(raw)
    icon = first_custom_emoji_id(entities)
    label = strip_custom_emoji_spans(text, entities) if icon else " ".join(text.split())
    if icon:
        fields["icon_custom_emoji_id"] = icon
    return InlineKeyboardButton(text=label or TEXTS[key].default, **fields)


def _fill(text: str, values: dict[str, Any], *, escape: bool) -> str:
    for name, value in values.items():
        shown = "" if value is None else str(value)
        text = text.replace(f"{{{name}}}", html.escape(shown, quote=False) if escape else shown)
    return text


def _emoji_spans(
    text: str, entities: list[MessageEntity] | None, *, lead: int, size: int
) -> list[tuple[int, int, str]]:
    """Premium emoji as (start, end, id) in Python characters of the stripped text."""
    if not entities:
        return []
    starts = {utf16_len(text[:index]): index for index in range(len(text) + 1)}
    spans = []
    for entity in sorted(entities, key=lambda e: int(e.offset)):
        if not entity.custom_emoji_id:
            continue
        start = starts.get(int(entity.offset))
        end = starts.get(int(entity.offset) + int(entity.length))
        if start is None or end is None or start < lead or end - lead > size:
            continue
        spans.append((start - lead, end - lead, str(entity.custom_emoji_id)))
    previous_end = 0
    ordered = []
    for start, end, emoji_id in spans:
        if start >= previous_end:
            ordered.append((start, end, emoji_id))
            previous_end = end
    return ordered
