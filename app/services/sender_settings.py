"""The bot settings of the bot sending a message, for messages sent outside an update.

A notice from a job or the web panel has no update, so the per-update settings
(``app/bot/screen_settings.py``) are not there. The sending bot's Telegram id says whose bot it
is: a shop's bot gets that shop's settings, the platform bot the platform's, and any other bot
none, so one shop's labels never show in another shop's chat.
"""

from __future__ import annotations

import logging
import time

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import ResellerProfile
from app.db.session import SessionLocal
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)

PLATFORM = 0
UNKNOWN = -1
# Bot id -> (monotonic time, shop user id | PLATFORM | UNKNOWN); a shop's bot rarely changes.
_OWNERS: dict[int, tuple[float, int]] = {}
OWNER_TTL_SECONDS = 300.0
OWNER_CACHE_LIMIT = 2_000


def _platform_bot_id() -> int | None:
    head = (get_settings().bot_token or "").split(":", 1)[0].strip()
    return int(head) if head.isdigit() else None


def _remember(bot_id: int, owner: int) -> int:
    if len(_OWNERS) >= OWNER_CACHE_LIMIT:
        _OWNERS.clear()
    _OWNERS[bot_id] = (time.monotonic(), owner)
    return owner


async def _owner(session: AsyncSession, bot_id: int) -> int:
    hit = _OWNERS.get(bot_id)
    if hit and time.monotonic() - hit[0] < OWNER_TTL_SECONDS:
        return hit[1]
    if bot_id == _platform_bot_id():
        return _remember(bot_id, PLATFORM)
    shop = await session.scalar(
        select(ResellerProfile.user_id).where(ResellerProfile.bot_telegram_id == bot_id).limit(1)
    )
    return _remember(bot_id, int(shop) if shop else UNKNOWN)


async def sending_bot_settings(bot_id: int) -> dict[str, str] | None:
    """Settings of the bot with Telegram id ``bot_id``; None when unknown or unreadable."""
    try:
        async with SessionLocal() as session:
            owner = await _owner(session, int(bot_id))
            if owner == UNKNOWN:
                return None
            return await get_all_settings(session, reseller_id=owner or None)
    except (SQLAlchemyError, OSError):
        logger.warning("sending bot settings could not be loaded bot=%s", bot_id, exc_info=True)
        return None


def clear_sender_cache() -> None:
    _OWNERS.clear()
