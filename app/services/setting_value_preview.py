"""A setting's current value as a short line, for the field buttons of the bot's settings.

The owner sees what is saved without opening each field. Secret fields never come here: the
handlers show only whether they are set (``app/bot/secret_fields.py``).
"""

from __future__ import annotations

from app.services.numbers import to_fa_digits
from app.services.rich_text import rich_plain_text

BUTTON_PREVIEW_CHARS = 28
EMPTY_MARK = "—"


def value_preview(raw: str | None, *, limit: int = BUTTON_PREVIEW_CHARS, is_number: bool = False) -> str:
    """The saved text on one line, cut to *limit* characters; «—» when it is empty."""
    text = " ".join(rich_plain_text(raw).split())
    if not text:
        return EMPTY_MARK
    if is_number:
        return to_fa_digits(text)
    if len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text
