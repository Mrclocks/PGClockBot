"""The «قطع پیام‌های پیشنهادی» button under campaign messages and discount announcements, per shop.

Each shop decides whether the button is shown and what it says. Turning it off only removes the
button: customers who already opted out stay opted out, and ``/marketing`` still switches the
messages on and off. Reading never fails: a missing or blank value falls back to its default.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.numbers import to_fa_digits
from app.services.users import set_settings_bulk

ENABLED_KEY = "campaign_optout_button_enabled"
LABEL_KEY = "campaign_optout_button_label"
DEFAULT_LABEL = "قطع پیام‌های پیشنهادی"
OPTOUT_CALLBACK = "campaign:optout"
LABEL_LIMIT = 40
_OFF = {"0", "false", "off", "no"}


@dataclass(frozen=True, slots=True)
class OptoutButton:
    enabled: bool
    label: str


def optout_button(ui: Mapping[str, str]) -> OptoutButton:
    """The shop's choice; shown with the default text unless the shop turned it off."""
    enabled = str(ui.get(ENABLED_KEY, "1")).strip().lower() not in _OFF
    label = " ".join(str(ui.get(LABEL_KEY) or "").split())[:LABEL_LIMIT] or DEFAULT_LABEL
    return OptoutButton(enabled=enabled, label=label)


def optout_markup(ui: Mapping[str, str]) -> InlineKeyboardMarkup | None:
    """The keyboard under a marketing message, or None when the shop hides the button."""
    button = optout_button(ui)
    if not button.enabled:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=button.label, callback_data=OPTOUT_CALLBACK)]]
    )


def clean_label(raw: str) -> str:
    """One line of at most ``LABEL_LIMIT`` characters; blank keeps the default text."""
    label = " ".join(str(raw or "").split())
    if len(label) > LABEL_LIMIT:
        raise ValueError(f"متن دکمه حداکثر {to_fa_digits(LABEL_LIMIT)} نویسه باشد")
    return label


async def save_optout_button(session: AsyncSession, shop_id: int | None, *, enabled: bool, label: str) -> None:
    """Store the shop's choice (``None`` is the platform bot); commits."""
    values = {ENABLED_KEY: "1" if enabled else "0", LABEL_KEY: clean_label(label)}
    await set_settings_bulk(session, values, reseller_id=int(shop_id) if shop_id else 0)
