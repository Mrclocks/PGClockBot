"""Count what a shop has committed of its admin's volume limit, from the panel itself.

Committed is what the admin has used plus what its customers may still use, whoever made them and
wherever they were made or changed. The two add up to the same number while a customer uses its
volume, so the count only moves when volume is given or taken back.

The customers are listed first and the admin's use is read after them: traffic in between is counted
twice, never missed. A failed or incomplete listing keeps the previous count, so a panel outage never
frees volume. Volume given after the listing began stays counted through its hold
(``volume_allocation``) until the next count. No transaction is open while the panel is called.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from weakref import WeakKeyDictionary

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import ResellerProfile, UserService, VolumeHold
from app.py_compat import timeout as asyncio_timeout
from app.services import pasarguard
from app.services.billing import BILLING_MODE_PAYG
from app.services.db_safe import rollback_quiet
from app.services.list_query import extract_list_total
from app.services.panel_identity import still_on_panel
from app.services.pg_read_cache import uncached_reads
from app.services.switched_off import is_switched_off

logger = logging.getLogger(__name__)

SETTING_SYNC_MINUTES = "volume_external_sync_minutes"
DEFAULT_SYNC_MINUTES = 15
MAX_SYNC_MINUTES = 1440
# A count older than this many periods is shown as stale on the capacity page.
STALE_PERIODS = 2
PAGE_SIZE = 200
# A shop with more panel users than this is not counted (kept at its last count) and logged.
MAX_PANEL_USERS = 50_000
SHOP_TIMEOUT_SECONDS = 120.0
# A sale waits for this count, so it gets less time; the saved count decides after it.
RECOUNT_TIMEOUT_SECONDS = 25.0
# A shop at its limit must not list its users again for every tap of every customer.
RECOUNT_GAP = timedelta(seconds=5)
STORE_LOCK_TIMEOUT = "5s"
CONCURRENCY = 3
DUE_BATCH = 100
# Keeps IN lists well under the asyncpg bound-parameter limit.
IN_CHUNK = 500
# One entry per gated shop that ran out of room; shops are few.
# Kept per event loop, because a lock that was once waited for belongs to its loop.
_recount_locks: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[int, asyncio.Lock]] = WeakKeyDictionary()


class PanelListingIncomplete(Exception):
    """The panel's user list could not be read in full; the old total stays."""


@dataclass(frozen=True, slots=True)
class PanelUserLimit:
    """The few fields the counts need; a full panel user row is several kilobytes."""

    pg_id: int
    username: str
    limit_bytes: int
    used_bytes: int = 0
    is_off: bool = False

    @property
    def left_bytes(self) -> int:
        """What this user may still use; an unlimited one counts as zero, like everywhere in this count."""
        return max(0, self.limit_bytes - self.used_bytes)

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> PanelUserLimit | None:
        """A row without an integer id cannot be matched or de-duplicated and is skipped."""
        uid = row.get("id")
        if not isinstance(uid, int) or isinstance(uid, bool):
            return None
        return cls(
            uid, str(row.get("username") or "").strip().lower(), panel_user_limit_bytes(row),
            used_bytes=_positive_bytes(row.get("used_traffic")), is_off=is_switched_off(row),
        )


@dataclass(frozen=True, slots=True)
class CountResult:
    shop_id: int
    committed_bytes: int | None
    error: str | None = None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def sync_period_minutes(raw: str | None) -> int:
    try:
        minutes = int(str(raw or "").strip())
    except ValueError:
        return DEFAULT_SYNC_MINUTES
    return max(1, min(MAX_SYNC_MINUTES, minutes))


async def get_count_minutes(session: AsyncSession) -> int:
    # Function-local: app.services.users imports the order flow, which imports the volume gate.
    from app.services.users import get_setting

    return sync_period_minutes(await get_setting(session, SETTING_SYNC_MINUTES, str(DEFAULT_SYNC_MINUTES)))


def count_is_stale(counted_at: datetime | None, *, period_minutes: int, now: datetime | None = None) -> bool:
    if counted_at is None:
        return True
    if counted_at.tzinfo is None:
        counted_at = counted_at.replace(tzinfo=timezone.utc)
    return (now or _utcnow()) - counted_at > timedelta(minutes=int(period_minutes) * STALE_PERIODS)


def panel_user_limit_bytes(user: dict[str, Any]) -> int:
    """Positive finite limit; unlimited (0) and missing count as zero, like local services."""
    return _positive_bytes(user.get("data_limit"))


def _positive_bytes(raw: object) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        return 0
    return raw if raw > 0 else 0


def _page_users(data: Any) -> list[dict[str, Any]]:
    users = (data.get("users") or data.get("items") or []) if isinstance(data, dict) else data
    return [row for row in users if isinstance(row, dict)] if isinstance(users, list) else []


async def list_panel_users_for_admin(pg: Any, admin_username: str) -> list[PanelUserLimit]:
    """Every panel user owned by ``admin_username``; raise when the list cannot be read in full.

    Users created or deleted while paging can shift offsets, so the result is checked against
    the panel's own total and refused when they disagree. Only the counted fields are kept
    from each page, so a shop with tens of thousands of users does not hold every full row.
    """
    by_id: dict[int, PanelUserLimit] = {}
    total: int | None = None
    offset = 0
    while offset <= MAX_PANEL_USERS:
        data = await pg.get_users(admin=admin_username, limit=PAGE_SIZE, offset=offset)
        if total is None:
            total = extract_list_total(data) if isinstance(data, dict) else None
        page = _page_users(data)
        for row in page:
            user = PanelUserLimit.from_row(row)
            if user is not None:
                by_id[user.pg_id] = user
        if len(page) < PAGE_SIZE:
            break
        offset += PAGE_SIZE
    else:
        raise PanelListingIncomplete("too many panel users")
    if total is not None and total != len(by_id):
        raise PanelListingIncomplete("panel list changed while paging")
    return list(by_id.values())


async def customers_left_bytes(session: AsyncSession, shop_id: int, customers: Sequence[PanelUserLimit]) -> int:
    """What the customers may still use; a cancelled service that is off will use nothing more."""
    off = [user.pg_id for user in customers if user.is_off]
    cancelled: set[int] = set()
    for start in range(0, len(off), IN_CHUNK):
        cancelled.update(await session.scalars(
            select(UserService.pg_user_id).where(
                UserService.shop_id == int(shop_id), UserService.is_cancelled.is_(True), still_on_panel(),
                UserService.pg_user_id.in_(off[start:start + IN_CHUNK]),
            )
        ))
    return sum(user.left_bytes for user in customers if user.pg_id not in cancelled)


async def due_shop_ids(session: AsyncSession, *, period_minutes: int, limit: int = DUE_BATCH) -> list[int]:
    """Gated shops whose count is older than half a period, never-counted and oldest first."""
    cutoff = _utcnow() - timedelta(minutes=period_minutes) / 2
    counted = ResellerProfile.committed_counted_at
    rows = await session.scalars(
        select(ResellerProfile.user_id)
        .where(
            ResellerProfile.is_active.is_(True),
            ResellerProfile.allow_volume_oversell.is_(False),
            func.lower(ResellerProfile.billing_mode) != BILLING_MODE_PAYG,
            ResellerProfile.pg_admin_username.is_not(None),
            or_(counted.is_(None), counted <= cutoff),
        )
        .order_by(counted.is_not(None), counted, ResellerProfile.user_id)
        .limit(int(limit))
    )
    return [int(x) for x in rows]


@dataclass(frozen=True, slots=True)
class _PanelReading:
    """The panel's own numbers; ``started_at`` is the database's clock before the first call."""

    started_at: datetime
    customers: list[PanelUserLimit]
    used_bytes: int


async def _read_panel(
    sessions: async_sessionmaker[AsyncSession], shop_id: int, *, seconds: float
) -> _PanelReading | None:
    """None when the shop has no panel admin."""
    async with sessions() as session:
        uname, started_at = (
            await session.execute(
                select(ResellerProfile.pg_admin_username, func.clock_timestamp()).where(
                    ResellerProfile.user_id == int(shop_id)
                )
            )
        ).first() or (None, None)
        if not (uname or "").strip():
            return None
    # The session is closed here: nothing is held while the panel is paged.
    pg = pasarguard.get_pg()
    with uncached_reads():
        return await _read_admin(pg, uname.strip(), started_at, seconds=seconds)


async def _read_admin(pg: Any, uname: str, started_at: datetime, *, seconds: float) -> _PanelReading:
    async with asyncio_timeout(seconds):
        customers = await list_panel_users_for_admin(pg, uname)
        admin = await pg.get_admin(uname)
    if not isinstance(admin, dict) or not admin:
        raise PanelListingIncomplete("the panel has no such admin")
    return _PanelReading(started_at, customers, _positive_bytes(admin.get("used_traffic")))


async def _store(session: AsyncSession, shop_id: int, reading: _PanelReading) -> int:
    committed = reading.used_bytes + await customers_left_bytes(session, shop_id, reading.customers)
    # The writer may wait for a sale of the same shop, never for long: the next count comes soon.
    await session.execute(text(f"SET LOCAL lock_timeout = '{STORE_LOCK_TIMEOUT}'"))
    counted = ResellerProfile.committed_counted_at
    await session.execute(
        update(ResellerProfile)
        # Two counts may overlap; the one that began later is the truth.
        .where(ResellerProfile.user_id == int(shop_id), or_(counted.is_(None), counted < reading.started_at))
        .values(committed_volume_bytes=committed, committed_counted_at=reading.started_at)
        .execution_options(synchronize_session=False)
    )
    # Granted before the listing began, so the listing already has them.
    await session.execute(
        delete(VolumeHold).where(VolumeHold.shop_id == int(shop_id), VolumeHold.granted_at < reading.started_at)
    )
    await session.commit()
    return committed


async def count_shop(
    sessions: async_sessionmaker[AsyncSession], shop_id: int, *, seconds: float = SHOP_TIMEOUT_SECONDS
) -> CountResult:
    """Count one shop and store the result; on any failure the previous count stays."""
    try:
        reading = await _read_panel(sessions, shop_id, seconds=seconds)
    except Exception as exc:
        # Unreachable panel, refused login or a shifting list: the old count keeps counting.
        logger.warning("volume count: panel read failed shop=%s", shop_id, exc_info=True)
        return CountResult(shop_id=shop_id, committed_bytes=None, error=type(exc).__name__)
    if reading is None:
        return CountResult(shop_id=shop_id, committed_bytes=None, error="no_pg_admin")
    async with sessions() as session:
        try:
            committed = await _store(session, shop_id, reading)
        except SQLAlchemyError as exc:
            logger.warning("volume count: store failed shop=%s", shop_id, exc_info=True)
            await rollback_quiet(session)
            return CountResult(shop_id=shop_id, committed_bytes=None, error=type(exc).__name__)
    return CountResult(shop_id=shop_id, committed_bytes=committed)


async def _counted_just_now(sessions: async_sessionmaker[AsyncSession], shop_id: int) -> bool:
    async with sessions() as session:
        return bool(await session.scalar(
            select(ResellerProfile.committed_counted_at > func.clock_timestamp() - RECOUNT_GAP).where(
                ResellerProfile.user_id == int(shop_id)
            )
        ))


def _recount_lock(shop_id: int) -> asyncio.Lock:
    return _recount_locks.setdefault(asyncio.get_running_loop(), {}).setdefault(int(shop_id), asyncio.Lock())


async def recount_now(session: AsyncSession, shop_id: int) -> bool:
    """Count a shop for the sale that waits for it; False when the panel did not answer.

    It reads and writes through its own sessions, so nothing of the caller's is committed. Sales of one
    shop that wait together share one count.
    """
    sessions = async_sessionmaker(session.bind, expire_on_commit=False)
    async with _recount_lock(shop_id):
        if await _counted_just_now(sessions, shop_id):
            return True
        result = await count_shop(sessions, int(shop_id), seconds=RECOUNT_TIMEOUT_SECONDS)
    return result.error is None


async def forget_recent_count(session: AsyncSession, pg_usernames: Iterable[str]) -> None:
    """A renewal emptied these admins' counters: the next refused sale counts again at once (the caller commits).

    The saved number stays, so nothing is oversold and a silent panel still has it.
    """
    await session.execute(
        update(ResellerProfile)
        .where(ResellerProfile.pg_admin_username.in_(list(pg_usernames)))
        .values(committed_counted_at=ResellerProfile.committed_counted_at - RECOUNT_GAP)
        .execution_options(synchronize_session=False)
    )


async def run_volume_count(sessions: async_sessionmaker[AsyncSession]) -> list[CountResult]:
    """Count the due shops, a few at a time; one failing shop never stops the others."""
    async with sessions() as session:
        period = await get_count_minutes(session)
        shop_ids = await due_shop_ids(session, period_minutes=period)
    gate = asyncio.Semaphore(CONCURRENCY)

    async def one(shop_id: int) -> CountResult:
        async with gate:
            return await count_shop(sessions, shop_id)

    return list(await asyncio.gather(*(one(sid) for sid in shop_ids)))
