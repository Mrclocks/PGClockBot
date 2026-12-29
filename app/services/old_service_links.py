"""Subscription links customers saved from the bot this install was moved from.

The old bot could give ``https://its-domain/sub/<invoice id>`` instead of the panel's link. The import keeps
those ids (``OldServiceLink``) and this module finds the service's link of today. Changing a service's link
deletes its old ids (``subscription_link_store``), so an address that leaked does not outlive the change.
"""

from __future__ import annotations

import re
import time
from collections import OrderedDict

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import OldServiceLink, Setting, UserService

OLD_LINK_DOMAIN_KEY = "bot_migration_link_domain"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{4,64}")


def old_link_token(raw: object) -> str:
    """The id as it is stored; "" for a text no old link can carry. The old bots ignored its letter case."""
    text = str(raw or "").strip()
    return text.lower() if _TOKEN.fullmatch(text) else ""


async def old_link_target(session: AsyncSession, raw: str) -> str | None:
    """Where the old link goes now; None for an unknown one or a service that has no web link."""
    token = old_link_token(raw)
    if not token:
        return None
    url = await session.scalar(
        select(UserService.subscription_url)
        .join(OldServiceLink, OldServiceLink.service_id == UserService.id)
        .where(OldServiceLink.token == token, UserService.is_cancelled.is_(False))
    )
    return url if url and url.lower().startswith(("https://", "http://")) else None


async def has_old_links(session: AsyncSession) -> bool:
    return bool(await session.scalar(select(exists().select_from(OldServiceLink))))


async def count_old_links(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count(func.distinct(OldServiceLink.service_id)))) or 0)


async def old_bot_domain(session: AsyncSession) -> str:
    """The domain the export said the old links open on; "" when it did not say."""
    return await session.scalar(select(Setting.value).where(Setting.key == OLD_LINK_DOMAIN_KEY)) or ""


class MissLimiter:
    """Stops one address from trying ids until one opens; the ids of the old bots are short.

    Only misses count, and many customers share one address, so the limit leaves room for the apps of people
    whose service is gone. Kept in memory with a bound on the addresses it remembers.
    """

    def __init__(self, *, limit: int = 60, window: float = 600.0, max_keys: int = 10_000) -> None:
        self._limit, self._window, self._max_keys = limit, window, max_keys
        self._misses: OrderedDict[str, tuple[float, int]] = OrderedDict()

    def is_blocked(self, key: str) -> bool:
        started, count = self._misses.get(key, (0.0, 0))
        return count >= self._limit and time.monotonic() - started < self._window

    def miss(self, key: str) -> None:
        now = time.monotonic()
        started, count = self._misses.pop(key, (now, 0))
        self._misses[key] = (started, count + 1) if now - started < self._window else (now, 1)
        while len(self._misses) > self._max_keys:
            self._misses.popitem(last=False)
