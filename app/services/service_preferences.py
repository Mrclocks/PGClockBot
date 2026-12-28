"""A customer's own settings on one service: a nickname and whether its usage alerts are muted.

Both live on the service row and belong to whoever owns it now, so a transfer clears them
(``service_transfer``). Each write repeats the owner check in its ``UPDATE``: a service that changed
hands between the caller's check and the write is left alone. The caller has already checked that the
service was sold by the shop whose Mini App asks (``service_scope.customer_may_use_service``).
"""

from __future__ import annotations

import re
import unicodedata

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import UserService
from app.services.numbers import to_fa_digits

DISPLAY_NAME_MAX = 32
NAME_TOO_LONG = f"نام سرویس حداکثر {to_fa_digits(DISPLAY_NAME_MAX)} نویسه است"
SERVICE_GONE = "این سرویس دیگر در حساب شما نیست"
# Control and format characters (bidi overrides, zero-width joiners kept apart below) never belong in a label.
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn"})
# ZWNJ and ZWJ are format characters that Persian writing needs.
_KEPT_FORMAT_CHARS = frozenset({"‌", "‍"})
_SPACES = re.compile(r"\s+")


def clean_display_name(raw: object) -> str | None:
    """The label to store, or ``None`` to clear it; ``ValueError`` when it is too long or not text."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("نام سرویس نامعتبر است")
    text = unicodedata.normalize("NFC", raw)
    text = "".join(
        ch for ch in text
        if ch in _KEPT_FORMAT_CHARS or unicodedata.category(ch) not in _HIDDEN_CATEGORIES
    )
    text = _SPACES.sub(" ", text).strip(" ‌‍")
    if not text:
        return None
    if len(text) > DISPLAY_NAME_MAX:
        raise ValueError(NAME_TOO_LONG)
    return text


async def _update_own(session: AsyncSession, *, user_id: int, service_id: int, values: dict) -> None:
    result = await session.execute(
        update(UserService)
        .where(UserService.id == int(service_id), UserService.bot_user_id == int(user_id))
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        await session.rollback()
        raise LookupError(SERVICE_GONE)
    await session.commit()


async def set_display_name(session: AsyncSession, *, user_id: int, service_id: int, raw: object) -> str | None:
    """Save the customer's label for their service (empty clears it) and return what was stored."""
    name = clean_display_name(raw)
    await _update_own(session, user_id=user_id, service_id=service_id, values={"display_name": name})
    return name


async def set_alerts_muted(session: AsyncSession, *, user_id: int, service_id: int, muted: bool) -> bool:
    """Turn the service's low-volume and low-time alerts off (``muted``) or back on."""
    if not isinstance(muted, bool):
        raise ValueError("مقدار نامعتبر است")
    await _update_own(session, user_id=user_id, service_id=service_id, values={"alerts_muted": muted})
    return muted


def service_label(service: object) -> str:
    """What the customer calls the service: their own name for it, else the panel username."""
    own = (getattr(service, "display_name", None) or "").strip()
    return own or str(getattr(service, "pg_username", None) or "")


def owner_reset_values() -> dict[str, object]:
    """Column values a service gets when it moves to a new owner: none of the old owner's choices."""
    return {"display_name": None, "alerts_muted": False}
