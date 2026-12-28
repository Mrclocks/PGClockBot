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
from collections.abc import Awaitable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, TypeVar
from weakref import WeakKeyDictionary

import httpx
from sqlalchemy import Interval, delete, func, literal, or_, select, text, update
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
T = TypeVar("T")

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
# Shops whose customers are listed before one read of all admins gives their use.
ADMIN_READ_CHUNK = 20
# A shop that could not be counted waits 2, 4, 8, … minutes, so it never takes the place of the others.
RETRY_CAP_MINUTES = 30
_RETRY_DOUBLINGS = 5
# Keeps IN lists well under the asyncpg bound-parameter limit.
IN_CHUNK = 500
# One entry per gated shop that ran out of room; shops are few.
# Kept per event loop, because a lock that was once waited for belongs to its loop.
_recount_locks: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[int, asyncio.Lock]] = WeakKeyDictionary()


NO_ADMIN = "no_pg_admin"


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
    """Gated shops whose count is older than half a period, longest untouched first, never-tried ones before all.

    One whose last try failed stands where that try puts it, and not before its waiting time is over.
    """
    cutoff = _utcnow() - timedelta(minutes=period_minutes) / 2
    counted = ResellerProfile.committed_counted_at
    failures, failed_at = ResellerProfile.volume_count_failures, ResellerProfile.volume_count_failed_at
    wait = func.least(func.power(2, func.least(failures, _RETRY_DOUBLINGS)), RETRY_CAP_MINUTES)
    rows = await session.scalars(
        select(ResellerProfile.user_id)
        .where(
            ResellerProfile.is_active.is_(True),
            ResellerProfile.allow_volume_oversell.is_(False),
            func.lower(ResellerProfile.billing_mode) != BILLING_MODE_PAYG,
            ResellerProfile.pg_admin_username.is_not(None),
            or_(counted.is_(None), counted <= cutoff),
            or_(
                failures == 0, failed_at.is_(None),
                failed_at <= func.clock_timestamp() - wait * literal(timedelta(minutes=1), Interval),
            ),
        )
        .order_by(func.greatest(counted, failed_at).asc().nulls_first(), ResellerProfile.user_id)
        .limit(int(limit))
    )
    return [int(x) for x in rows]


@dataclass(frozen=True, slots=True)
class _PanelReading:
    """The panel's own numbers; ``started_at`` is the database's clock before the first call."""

    started_at: datetime
    customers: list[PanelUserLimit]
    used_bytes: int


@dataclass(frozen=True, slots=True)
class _ShopAdmin:
    """A shop's admin name, and the database's clock before anything of it was read."""

    username: str
    started_at: datetime


async def _shop_admin(sessions: async_sessionmaker[AsyncSession], shop_id: int) -> _ShopAdmin | None:
    """None when the shop has no panel admin. Its session is closed again before the panel is paged."""
    async with sessions() as session:
        row = (
            await session.execute(
                select(ResellerProfile.pg_admin_username, func.clock_timestamp()).where(
                    ResellerProfile.user_id == int(shop_id)
                )
            )
        ).first()
    username = str(row[0] or "").strip() if row else ""
    return _ShopAdmin(username, row[1]) if row and username else None


def _used_bytes(admin: Any) -> int:
    if not isinstance(admin, dict) or not admin:
        raise PanelListingIncomplete("the panel has no such admin")
    return _positive_bytes(admin.get("used_traffic"))


async def _read_panel(
    sessions: async_sessionmaker[AsyncSession], shop_id: int, *, seconds: float
) -> _PanelReading | None:
    """None when the shop has no panel admin."""
    admin = await _shop_admin(sessions, shop_id)
    if admin is None:
        return None
    pg = pasarguard.get_pg()
    with uncached_reads():
        async with asyncio_timeout(seconds):
            customers = await list_panel_users_for_admin(pg, admin.username)
            used = _used_bytes(await pg.get_admin(admin.username))
    return _PanelReading(admin.started_at, customers, used)


async def _store(session: AsyncSession, shop_id: int, reading: _PanelReading) -> int:
    committed = reading.used_bytes + await customers_left_bytes(session, shop_id, reading.customers)
    # The writer may wait for a sale of the same shop, never for long: the next count comes soon.
    await session.execute(text(f"SET LOCAL lock_timeout = '{STORE_LOCK_TIMEOUT}'"))
    counted = ResellerProfile.committed_counted_at
    await session.execute(
        update(ResellerProfile)
        # Two counts may overlap; the one that began later is the truth.
        .where(ResellerProfile.user_id == int(shop_id), or_(counted.is_(None), counted < reading.started_at))
        .values(
            committed_volume_bytes=committed, committed_counted_at=reading.started_at,
            volume_count_failures=0, volume_count_failed_at=None,
        )
        .execution_options(synchronize_session=False)
    )
    # Granted before the listing began, so the listing already has them.
    await session.execute(
        delete(VolumeHold).where(VolumeHold.shop_id == int(shop_id), VolumeHold.granted_at < reading.started_at)
    )
    await session.commit()
    return committed


async def _save(sessions: async_sessionmaker[AsyncSession], shop_id: int, reading: _PanelReading) -> CountResult:
    async with sessions() as session:
        try:
            committed = await _store(session, shop_id, reading)
        except SQLAlchemyError as exc:
            logger.warning("volume count: store failed shop=%s", shop_id, exc_info=True)
            await rollback_quiet(session)
            return CountResult(shop_id=shop_id, committed_bytes=None, error=type(exc).__name__)
    return CountResult(shop_id=shop_id, committed_bytes=committed)


def _unread(shop_id: int, exc: Exception) -> CountResult:
    # Unreachable panel, refused login or a shifting list: the old count keeps counting.
    logger.warning("volume count: panel read failed shop=%s", shop_id, exc_info=exc)
    return CountResult(shop_id=shop_id, committed_bytes=None, error=type(exc).__name__)


async def count_shop(
    sessions: async_sessionmaker[AsyncSession], shop_id: int, *, seconds: float = SHOP_TIMEOUT_SECONDS
) -> CountResult:
    """Count one shop and store the result; on any failure the previous count stays."""
    try:
        reading = await _read_panel(sessions, shop_id, seconds=seconds)
    except Exception as exc:
        return _unread(shop_id, exc)
    if reading is None:
        return CountResult(shop_id=shop_id, committed_bytes=None, error=NO_ADMIN)
    return await _save(sessions, shop_id, reading)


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


@dataclass(frozen=True, slots=True)
class _Listing:
    """A shop whose customers are read; its admin's use still has to be read after them."""

    shop_id: int
    admin: _ShopAdmin
    customers: list[PanelUserLimit]


async def _list_customers(
    sessions: async_sessionmaker[AsyncSession], pg: Any, shop_id: int
) -> _Listing | CountResult:
    try:
        admin = await _shop_admin(sessions, shop_id)
        if admin is None:
            return CountResult(shop_id=shop_id, committed_bytes=None, error=NO_ADMIN)
        async with asyncio_timeout(SHOP_TIMEOUT_SECONDS):
            return _Listing(shop_id, admin, await list_panel_users_for_admin(pg, admin.username))
    except Exception as exc:
        return _unread(shop_id, exc)


async def _admins_by_name(pg: Any) -> dict[str, dict[str, Any]]:
    """Every admin with its use, in one read; empty when the panel refuses it, and each is asked for alone."""
    try:
        async with asyncio_timeout(SHOP_TIMEOUT_SECONDS):
            admins = await pg.get_admins()
    except (pasarguard.PasarGuardError, httpx.HTTPError, TimeoutError):
        logger.warning("volume count: the admin list is unreadable", exc_info=True)
        return {}
    rows = admins if isinstance(admins, list) else []
    return {
        str(row.get("username") or "").strip(): row
        for row in rows if isinstance(row, dict) and row.get("used_traffic") is not None
    }


async def _finish(
    sessions: async_sessionmaker[AsyncSession], pg: Any, listing: _Listing, admins: dict[str, dict[str, Any]]
) -> CountResult:
    name = listing.admin.username
    try:
        async with asyncio_timeout(SHOP_TIMEOUT_SECONDS):
            used = _used_bytes(admins.get(name) or await pg.get_admin(name))
    except Exception as exc:
        return _unread(listing.shop_id, exc)
    return await _save(sessions, listing.shop_id, _PanelReading(listing.admin.started_at, listing.customers, used))


async def _count_chunk(
    sessions: async_sessionmaker[AsyncSession], shop_ids: Sequence[int], gate: asyncio.Semaphore
) -> list[CountResult]:
    """Count these shops with one read of the admins, made after every customer list (see the module's reason)."""
    pg = pasarguard.get_pg()

    async def gated(work: Awaitable[T]) -> T:
        async with gate:
            return await work

    with uncached_reads():
        found = await asyncio.gather(*(gated(_list_customers(sessions, pg, shop_id)) for shop_id in shop_ids))
        listings = [one for one in found if isinstance(one, _Listing)]
        admins = await _admins_by_name(pg) if len(listings) > 1 else {}
        counted = await asyncio.gather(*(gated(_finish(sessions, pg, one, admins)) for one in listings))
    return [one for one in found if isinstance(one, CountResult)] + list(counted)


async def _note_failures(sessions: async_sessionmaker[AsyncSession], results: Sequence[CountResult]) -> None:
    failed = [result.shop_id for result in results if result.error is not None]
    if not failed:
        return
    async with sessions() as session:
        await session.execute(
            update(ResellerProfile).where(ResellerProfile.user_id.in_(failed))
            .values(
                volume_count_failures=func.least(ResellerProfile.volume_count_failures, _RETRY_DOUBLINGS) + 1,
                volume_count_failed_at=func.clock_timestamp(),
            )
            .execution_options(synchronize_session=False)
        )
        await session.commit()


async def run_volume_count(sessions: async_sessionmaker[AsyncSession]) -> list[CountResult]:
    """Count the due shops, a few at a time; one failing shop never stops the others.

    When not one shop of a chunk could be read the panel is most likely away, so the rest is left for the
    next run, which starts with the shops this one did not reach.
    """
    async with sessions() as session:
        period = await get_count_minutes(session)
        shop_ids = await due_shop_ids(session, period_minutes=period)
    gate = asyncio.Semaphore(CONCURRENCY)
    results: list[CountResult] = []
    for start in range(0, len(shop_ids), ADMIN_READ_CHUNK):
        chunk = await _count_chunk(sessions, shop_ids[start:start + ADMIN_READ_CHUNK], gate)
        await _note_failures(sessions, chunk)
        results += chunk
        if len(chunk) == ADMIN_READ_CHUNK and all(result.error is not None for result in chunk):
            break
    return results
