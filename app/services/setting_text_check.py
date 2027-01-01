"""Check the message texts of a settings form before they are saved.

Telegram refuses a whole message for one open tag, so the mistake is named in the form instead of being
found by customers. Only changed texts are checked: an older broken text must not stop the rest of its
page from being saved (it is sent without its tags, see ``sendable_html``).
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache

from app.services.rich_text import HTML_TEXT_KEYS, check_html_text, is_same_web_text
from app.services.users import SETTING_GROUPS


@lru_cache(maxsize=1)
def _labels() -> dict[str, str]:
    return {field[0]: field[1] for fields in SETTING_GROUPS.values() for field in fields if field[0] in HTML_TEXT_KEYS}


def check_changed_texts(existing: Mapping[str, str | None], payload: Mapping[str, str]) -> None:
    """Refuse a changed message text with broken tags; ``ValueError`` names the field."""
    for key in HTML_TEXT_KEYS & payload.keys():
        value = payload[key] or ""
        if is_same_web_text(key, existing.get(key), value):
            continue
        try:
            check_html_text(value)
        except ValueError as exc:
            raise ValueError(f"{_labels().get(key, key)}: {exc}") from exc
