"""One-tap button colors: a button drawn in its own color that steps to the next color when tapped.

«🎨 رنگ دکمه‌ها» in the settings and the menu editor («✏️ حالت ویرایش منوها») both draw their
buttons with these helpers, so a color looks and changes the same way in either place. Callback
data carries the one-letter code of the color the button showed, which the handlers pass to
``cycle_button_color`` so a double tap moves a button one step only.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton

from app.services.button_color_editor import COLOR_NAMES, COLOR_SWATCHES, shared_button_count

CODE_TO_COLOR: dict[str, str] = {"w": "", "p": "primary", "s": "success", "d": "danger"}
COLOR_TO_CODE: dict[str, str] = {color: code for code, color in CODE_TO_COLOR.items()}
RESET_CODE = "x"
SHARED_MARK = "🔗"
CYCLE_HINT = "روی هر دکمه بزنید تا رنگش عوض شود: سفید ← آبی ← سبز ← قرمز ← سفید."
SHARED_HINT = f"{SHARED_MARK} یعنی رنگ این دکمه با دکمه‌های دیگر مشترک است و همه با هم عوض می‌شوند."


def color_code(color: str) -> str:
    """The callback code of *color*; an unknown color reads as white, like Telegram draws it."""
    return COLOR_TO_CODE.get(color, COLOR_TO_CODE[""])


def swatch(color: str) -> str:
    """«🔵 آبی»: the color's dot and name."""
    return f"{COLOR_SWATCHES.get(color, '⚪')} {COLOR_NAMES.get(color, color)}"


def is_shared(style_id: str) -> bool:
    return shared_button_count(style_id) > 1


def cycle_label(label: str, style_id: str) -> str:
    """The button's text, marked when changing its color also recolors other buttons."""
    return f"{label} {SHARED_MARK}" if is_shared(style_id) else label


def styled_button(text: str, callback_data: str, color: str) -> InlineKeyboardButton:
    """A button drawn in *color* (white draws with no style at all)."""
    if color:
        return InlineKeyboardButton(text=text, callback_data=callback_data, style=color)
    return InlineKeyboardButton(text=text, callback_data=callback_data)


def cycle_hint(*, any_shared: bool) -> str:
    return f"{CYCLE_HINT}\n{SHARED_HINT}" if any_shared else CYCLE_HINT


def color_toast(color: str) -> str:
    """What a tap answers: the color the button has now."""
    return f"رنگ: {swatch(color)}"
