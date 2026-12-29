"""Customer-facing text block listing the descriptions of shop categories and plans."""
from __future__ import annotations

import html
from collections.abc import Iterable

from app.services.bot_feedback_texts import PICK_CATEGORY_BELOW
from app.services.rich_text import premium_text_html

DESCRIPTION_LIMIT = 300
BLOCK_LIMIT = 2500


def description_html(item: object, *, limit: int | None = DESCRIPTION_LIMIT) -> str:
    """The item's description as Telegram HTML, with its premium emoji when edited in the bot."""
    text = str(getattr(item, "description", None) or "").strip()
    packed = getattr(item, "description_rich", None)
    if limit is None or len(text) <= limit:
        return premium_text_html(text, packed)
    cut = len(text[: limit - 1].rstrip())
    return premium_text_html(text, packed, end=cut) + "…"


def describe_items(items: Iterable[object], *, label: str | None = None) -> str:
    """HTML lines «name — description» for items that have a description.

    Returns an empty string when no item has one, so callers can append it unconditionally.
    ``label`` overrides the item's own name (used for category button labels).
    """
    lines: list[str] = []
    size = 0
    for item in items:
        description = str(getattr(item, "description", None) or "").strip()
        name = str(label or getattr(item, "name", "") or "").strip()
        if not description or not name:
            continue
        line = f"<b>{html.escape(name)}</b>\n{description_html(item)}"
        size += len(line)
        if size > BLOCK_LIMIT:
            break
        lines.append(line)
    return "\n\n".join(lines)


def with_descriptions(body: str, items: Iterable[object]) -> str:
    """``body`` followed by the items' descriptions, when any exist."""
    block = describe_items(items)
    return f"{body}\n\n{block}" if block else body


def category_intro(category: object) -> str:
    """HTML heading for a category's plan list: its bold name, then its whole description when it has one."""
    name = str(getattr(category, "name", "") or "").strip()
    lines = [f"<b>{html.escape(name)}</b>"] if name else []
    if str(getattr(category, "description", None) or "").strip():
        lines.append(description_html(category, limit=None))
    return "\n".join(lines)


def category_picker_body(categories: Iterable[object]) -> str:
    """The category step of every plan list in the bot: the prompt, then the start of each category's description."""
    return with_descriptions(PICK_CATEGORY_BELOW, categories)


def category_plans_body(category: object | None, plans: Iterable[object], *, prompt: str) -> str:
    """One category's plan list: its whole description, the prompt, then each plan's description."""
    body = with_descriptions(prompt, plans)
    note = description_html(category, limit=None) if category is not None else ""
    return f"{note}\n\n{body}" if note else body


def with_category_intro(category: object, body: str) -> str:
    """``body`` under the category's name and description (see ``category_intro``)."""
    intro = category_intro(category)
    return f"{intro}\n\n{body}" if intro else body
