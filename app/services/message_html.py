"""Turn what staff typed in Telegram into the HTML every editable message is stored and sent as.

A Telegram message carries its formatting as entities beside the text. Staff also type tags by hand
(``<b>…</b>``), and Telegram adds entities of its own for links, @names and hashtags. Here all three
become one HTML text: real formatting turns into tags, typed tags stay tags, and the entities Telegram
added by itself are ignored, since it finds those again in the sent message.
"""

from __future__ import annotations

import html
from collections.abc import Sequence
from html.parser import HTMLParser

from aiogram.types import Message, MessageEntity
from aiogram.utils.text_decorations import HtmlDecoration, html_decoration

from app.services.telegram_html import escape_unsupported, normalize_telegram_html

# Entities someone applied on purpose. Links, @names, hashtags, phone and card numbers are found by Telegram itself.
FORMATTING_TYPES = frozenset(
    {
        "bold", "italic", "underline", "strikethrough", "spoiler", "blockquote", "expandable_blockquote",
        "code", "pre", "text_link", "text_mention", "custom_emoji", "date_time",
    }
)
# What an entity needs to become a tag; one stored without it is left as plain text.
_NEEDED_FIELD = {
    "text_link": "url", "text_mention": "user", "custom_emoji": "custom_emoji_id", "date_time": "unix_time",
}
ELLIPSIS = "…"


class _TypedTagDecoration(HtmlDecoration):
    """Entities to tags, keeping the supported tags that were typed as text."""

    def quote(self, value: str) -> str:
        return escape_unsupported(value)

    def code(self, value: str) -> str:
        return super().code(_literal(value))

    def pre(self, value: str) -> str:
        return super().pre(_literal(value))

    def pre_language(self, value: str, language: str) -> str:
        return super().pre_language(_literal(value), language)


_typed_tags = _TypedTagDecoration()


def _literal(value: str) -> str:
    """Typed tags inside code are code, not formatting."""
    return value.replace("<", "&lt;").replace(">", "&gt;")


def formatting_entities(entities: Sequence[MessageEntity] | None) -> list[MessageEntity]:
    """The entities someone applied on purpose and that can be written as a tag."""
    kept = []
    for entity in entities or []:
        kind = entity.type.value if hasattr(entity.type, "value") else str(entity.type)
        needed = _NEEDED_FIELD.get(kind)
        if kind in FORMATTING_TYPES and (needed is None or getattr(entity, needed, None)):
            kept.append(entity)
    return kept


def entities_html(text: str, entities: Sequence[MessageEntity] | None, *, strict: bool = False) -> str:
    """``text`` with its formatting as HTML.

    Without any formatting the text is returned as typed, so a tag written by hand works the same with or
    without a link or an @name beside it. Typed tags that do not fit the formatting are shown as text, or
    raise ``ValueError`` with a message for the editor when ``strict``.
    """
    kept = formatting_entities(entities)
    if not kept:
        return text
    try:
        return normalize_telegram_html(_typed_tags.unparse(text, kept))
    except ValueError:
        if strict:
            raise
        return html_decoration.unparse(text, kept)


def message_html(message: Message, *, strict: bool = False) -> str:
    """The text or caption of a Telegram message as HTML, see ``entities_html``."""
    if message.text is not None:
        return entities_html(message.text, message.entities, strict=strict)
    return entities_html(message.caption or "", message.caption_entities, strict=strict)


class _VisibleText(HTMLParser):
    """Collects the text a Telegram-HTML string shows; tags are dropped, <br> becomes a newline."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br":
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def html_visible_text(markup: str) -> str:
    """What a Telegram-HTML text looks like on screen, as plain text."""
    parser = _VisibleText()
    parser.feed(markup)
    parser.close()
    return "".join(parser.parts)


def fit_html(markup: str, limit: int) -> str:
    """``markup`` when it shows at most ``limit`` characters, else its plain text cut there.

    Telegram counts the text without tags, and a cut through a tag would make it refuse the message.
    """
    shown = html_visible_text(markup)
    if len(shown.encode("utf-16-le")) // 2 <= limit:
        return markup
    cut = shown.encode("utf-16-le")[: (limit - 1) * 2].decode("utf-16-le", errors="ignore").rstrip()
    return html.escape(cut, quote=False) + ELLIPSIS
