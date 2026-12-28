"""What a customer agrees to before asking a representative for sub-representation: its own terms, kept by shop."""

from __future__ import annotations

import html
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.child_packages import own_profile
from app.services.child_sales_fields import TERMS_BUTTON, TERMS_DEFAULTS, TERMS_ON, TERMS_REASKS, TERMS_TEXT
from app.services.rich_text import unpack_rich_text
from app.services.users import get_setting_values, set_settings_bulk

TERMS_MAX = 3000
# What Telegram shows of a button; ``terms.build_prompt`` cuts there too.
BUTTON_MAX = 64
TERMS_TOO_LONG = "متن قوانین حداکثر ۳۰۰۰ حرف است"
BUTTON_TOO_LONG = "متن دکمه حداکثر ۶۴ حرف است"
_ON = frozenset({"1", "true", "yes", "on"})


@dataclass(frozen=True, slots=True)
class SalesTerms:
    """``text`` stays when the switch is off; without a text nothing is asked, whatever the switch says."""

    is_on: bool
    text: str
    button: str
    asks_again: bool

    @property
    def is_asked(self) -> bool:
        return self.is_on and bool(self.text)

    def as_settings(self) -> dict[str, str]:
        """The values of the settings page, unescaped."""
        return {
            TERMS_ON: str(int(self.is_on)), TERMS_TEXT: self.text, TERMS_BUTTON: self.button, TERMS_REASKS: str(int(self.asks_again)),
        }


async def terms_of(session: AsyncSession, shop_id: int) -> SalesTerms:
    values = await get_setting_values(session, TERMS_DEFAULTS, reseller_id=int(shop_id))
    return SalesTerms(
        is_on=values[TERMS_ON] in _ON,
        text=html.unescape(unpack_rich_text(values[TERMS_TEXT])[0] or ""),
        button=unpack_rich_text(values[TERMS_BUTTON])[0] or TERMS_DEFAULTS[TERMS_BUTTON],
        asks_again=values[TERMS_REASKS] in _ON,
    )


def clean_terms(text: str) -> str:
    clean = text.strip()
    if len(clean) > TERMS_MAX:
        raise ValueError(TERMS_TOO_LONG)
    return clean


def clean_button(text: str) -> str:
    """One line; empty is the usual word."""
    clean = " ".join(text.split())
    if len(clean) > BUTTON_MAX:
        raise ValueError(BUTTON_TOO_LONG)
    return clean or TERMS_DEFAULTS[TERMS_BUTTON]


async def save_terms(
    session: AsyncSession, staff: Mapping[str, Any] | None, text: str | None = None, *,
    is_on: bool | None = None, button: str | None = None, asks_again: bool | None = None,
) -> SalesTerms:
    """Store what is given of the signed-in representative's own terms. A text alone also turns them on, and an
    empty one off. Commits."""
    shop_id = int((await own_profile(session, staff)).user_id)
    changed: dict[str, str] = {}
    if text is not None:
        clean = clean_terms(text)
        # Sent to customers as Telegram HTML, so it is kept escaped.
        changed[TERMS_TEXT] = html.escape(clean)
        is_on = bool(clean) if is_on is None else is_on
    if button is not None:
        changed[TERMS_BUTTON] = clean_button(button)
    for key, flag in ((TERMS_ON, is_on), (TERMS_REASKS, asks_again)):
        if flag is not None:
            changed[key] = str(int(flag))
    if changed:
        await set_settings_bulk(session, changed, reseller_id=shop_id)
    return await terms_of(session, shop_id)
