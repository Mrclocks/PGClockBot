"""The assistant's switch and monthly limit, stored as ordinary settings.

The assistant is off until the owner turns it on. While it is off nothing else of it runs: no menu
button, no page asset, no job and no AI request; the saved models and chats stay until they are erased.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import delete
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AssistantAction, AssistantMessage, AssistantModel, AssistantUsage
from app.services.db_safe import rollback_quiet
from app.services.users import get_setting_values, set_setting

logger = logging.getLogger(__name__)

ENABLED_KEY = "assistant_enabled"
MONTHLY_TOKENS_KEY = "assistant_monthly_tokens"
UNLIMITED = 0
DEFAULT_MONTHLY_TOKENS = 2_000_000
# What the owner may choose; one tap, never typed.
MONTHLY_TOKEN_CHOICES: tuple[int, ...] = (500_000, 1_000_000, 2_000_000, 5_000_000, 10_000_000, UNLIMITED)
SETTING_DEFAULTS: dict[str, str] = {ENABLED_KEY: "0", MONTHLY_TOKENS_KEY: str(DEFAULT_MONTHLY_TOKENS)}
INVALID_LIMIT = "سقف ماهانه معتبر نیست."
# Every panel page asks whether to draw the button, so the answer is read from the database at most this often.
_CACHE_TTL_SEC = 30.0
_cache: tuple[float, bool] | None = None


@dataclass(frozen=True, slots=True)
class AssistantConfig:
    enabled: bool
    # ``UNLIMITED`` means no monthly limit.
    monthly_tokens: int


def is_switched_on(values: Mapping[str, object] | None) -> bool:
    return str((values or {}).get(ENABLED_KEY) or "0") == "1"


def _monthly_tokens(raw: str) -> int:
    value = int(raw) if raw.isascii() and raw.isdigit() else DEFAULT_MONTHLY_TOKENS
    return value if value in MONTHLY_TOKEN_CHOICES else DEFAULT_MONTHLY_TOKENS


async def load_config(session: AsyncSession) -> AssistantConfig:
    """Both settings read fresh, so a switch turned off is obeyed by the very next message."""
    values = await get_setting_values(session, SETTING_DEFAULTS)
    return AssistantConfig(is_switched_on(values), _monthly_tokens(str(values[MONTHLY_TOKENS_KEY] or "")))


def invalidate_cache() -> None:
    global _cache
    _cache = None


async def button_visible(session: AsyncSession) -> bool:
    """Whether panel pages draw the button: cached briefly, hidden on any failure."""
    global _cache
    now = time.monotonic()
    if _cache is not None and now - _cache[0] < _CACHE_TTL_SEC:
        return _cache[1]
    try:
        enabled = (await load_config(session)).enabled
    except SQLAlchemyError:
        logger.warning("assistant switch could not be read; hiding the button", exc_info=True)
        await rollback_quiet(session)
        return False
    _cache = (now, enabled)
    return enabled


async def set_enabled(session: AsyncSession, enabled: bool) -> None:
    await set_setting(session, ENABLED_KEY, "1" if enabled else "0")
    invalidate_cache()


async def set_monthly_tokens(session: AsyncSession, tokens: int) -> None:
    if tokens not in MONTHLY_TOKEN_CHOICES:
        raise ValueError(INVALID_LIMIT)
    await set_setting(session, MONTHLY_TOKENS_KEY, str(tokens))


async def erase_everything(session: AsyncSession, *, shop_id: int | None) -> None:
    """Turn the assistant off and delete the shop's models with their keys, its chats, prepared changes and usage."""
    await set_enabled(session, False)
    for model in (AssistantModel, AssistantMessage, AssistantAction):
        scope = model.shop_id.is_(None) if shop_id is None else model.shop_id == int(shop_id)
        await session.execute(delete(model).where(scope))
    await session.execute(delete(AssistantUsage).where(AssistantUsage.shop_key == int(shop_id or 0)))
    await session.commit()
