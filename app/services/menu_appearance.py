"""How much of the bot's menus the owner has changed: button texts, colors, titles and row layouts."""

from __future__ import annotations

from collections.abc import Mapping

from app.services.numbers import to_fa_digits

# Settings an admin changes from the menu editor or the appearance forms.
APPEARANCE_KEY_PREFIXES: tuple[str, ...] = ("btn_", "screen_title_", "screen_caption_", "menu_rows_")


def customized_appearance_count(settings: Mapping[str, str], defaults: Mapping[str, str]) -> int:
    """Menu texts, colors and layouts whose stored value differs from the shipped default."""
    return sum(
        1
        for key, value in settings.items()
        if key.startswith(APPEARANCE_KEY_PREFIXES) and (value or "") != (defaults.get(key) or "")
    )


def customized_appearance_line(count: int) -> str:
    """The appearance screen's note on earlier changes; empty while every menu is as shipped."""
    if count <= 0:
        return ""
    return f"● {to_fa_digits(count)} مورد از متن، رنگ یا چیدمان منوها را قبلاً تغییر داده‌اید."
