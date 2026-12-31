"""Tell whether the connected PasarGuard is the panel this bot's services live on.

A bot connected to a freshly installed or another panel would sell from groups that do not exist, mark
every service as removed and refund what it cannot deliver. A sample of services that should still work is
looked up by panel id and username: the right panel knows them, another one next to none.
Nothing is written, and a panel that does not answer never counts as another panel.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import UserService
from app.services.panel_identity import is_other_user
from app.services.pasarguard import PasarGuardError, as_list
from app.services.pg_access import acl_from_admin_payload
from app.services.pg_read_cache import uncached_reads

logger = logging.getLogger(__name__)

# Half from the oldest services and half from the newest: a panel put back from an older backup lacks only the newest.
SAMPLE_HALF = 50
# One known service in ten is enough to be the same panel; with fewer than ten services, a single one.
KNOWN_SHARE = 10
# Missing users of the list are confirmed one by one, but never more than this many.
CONFIRM_LIMIT = 20
CONFIRM_CONCURRENCY = 5
READ_TIMEOUT_SECONDS = 20.0
NOT_FOUND, FORBIDDEN = 404, 403
# Answers of a panel that has no page for the signed-in admin, or keeps it from this login.
NO_OWN_ACCOUNT = frozenset({FORBIDDEN, NOT_FOUND, 405})


class PanelUnreadable(RuntimeError):
    """The panel did not answer, so nothing is known about either side."""


@dataclass(frozen=True, slots=True)
class PanelMatch:
    """How many of the ``checked`` services the panel knows under their own id and name."""

    checked: int
    found: int

    @property
    def is_other_panel(self) -> bool:
        """An id with its own name hardly ever matches by chance, so a small share already proves the panel."""
        return self.found * KNOWN_SHARE < self.checked


async def _sample(session: AsyncSession, *, platform_only: bool) -> dict[int, str]:
    """Panel id and name of services that should still work, by what the bot last saw."""
    query = select(UserService.pg_user_id, UserService.pg_username).where(
        UserService.pg_user_id > 0, func.trim(UserService.pg_username) != "",
        UserService.is_cancelled.is_(False), UserService.panel_missing_at.is_(None),
        UserService.volume_exhausted_at.is_(None),
        or_(UserService.quota_expire_at.is_(None), UserService.quota_expire_at > datetime.now(timezone.utc)),
    ).limit(SAMPLE_HALF)
    if platform_only:
        query = query.where(UserService.shop_id.is_(None))
    found: dict[int, str] = {}
    for order in (UserService.id.asc(), UserService.id.desc()):
        found.update({int(user_id): str(name) for user_id, name in await session.execute(query.order_by(order))})
    return found


async def signs_in_as_owner(pg: Any) -> bool:
    """A panel admin that is not the owner is told «not found» about other admins' users, groups and templates."""
    try:
        admin = await pg.get_current_admin()
    except PasarGuardError as exc:
        if exc.status_code in NO_OWN_ACCOUNT:
            return False
        raise
    _features, _role, is_owner = acl_from_admin_payload(admin)
    return is_owner


def _known(row: object, user_id: int, name: str) -> bool:
    return isinstance(row, Mapping) and row.get("id") == user_id and not is_other_user(name, dict(row))


async def _listed(pg: Any, wanted: Mapping[int, str]) -> set[int]:
    ids = sorted(wanted)
    rows = as_list(await pg.list_users_by_ids(ids), "users")
    return {user_id for row in rows if (user_id := row.get("id")) in wanted and _known(row, user_id, wanted[user_id])}


async def _confirmed(pg: Any, wanted: Mapping[int, str], ids: Sequence[int]) -> dict[int, bool]:
    """Whether the panel knows each of these users; one it refuses to tell about is left out."""
    turn = asyncio.Semaphore(CONFIRM_CONCURRENCY)

    async def look(user_id: int) -> bool | None:
        async with turn:
            try:
                return _known(await pg.get_user_by_id(user_id), user_id, wanted[user_id])
            except PasarGuardError as exc:
                if exc.status_code == NOT_FOUND:
                    return False
                if exc.status_code == FORBIDDEN:
                    return None
                raise

    answers = await asyncio.gather(*(look(user_id) for user_id in ids))
    return {user_id: answer for user_id, answer in zip(ids, answers, strict=True) if answer is not None}


async def _compare(pg: Any, wanted: Mapping[int, str]) -> PanelMatch:
    listed = await _listed(pg, wanted)
    match = PanelMatch(checked=len(wanted), found=len(listed))
    if not match.is_other_panel:
        return match
    # The list of an older panel may ignore the ids, so «not listed» alone proves nothing.
    absent = sorted(set(wanted) - listed)
    step = max(1, -(-len(absent) // CONFIRM_LIMIT))
    answers = await _confirmed(pg, wanted, absent[::step])
    known = sum(answers.values())
    # Nothing confirmed as missing proves nothing; one that is there after all means the list cannot be trusted.
    return PanelMatch(checked=len(answers), found=known) if known or not answers else match


async def match_panel(session: AsyncSession, pg: Any) -> PanelMatch:
    """Compare a sample of services with ``pg``; ``PanelUnreadable`` when the panel does not answer.

    Without a service that should still work there is nothing to compare, and the match holds.
    """
    try:
        with uncached_reads():
            is_owner = await asyncio.wait_for(signs_in_as_owner(pg), READ_TIMEOUT_SECONDS)
            wanted = await _sample(session, platform_only=not is_owner)
            # No transaction stays open while the panel answers.
            await session.commit()
            if not wanted:
                return PanelMatch(checked=0, found=0)
            match = await asyncio.wait_for(_compare(pg, wanted), READ_TIMEOUT_SECONDS)
    except (PasarGuardError, httpx.HTTPError, asyncio.TimeoutError, OSError) as exc:
        raise PanelUnreadable from exc
    if match.is_other_panel:
        logger.warning("the connected panel knows %s of %s sampled services", match.found, match.checked)
    return match
