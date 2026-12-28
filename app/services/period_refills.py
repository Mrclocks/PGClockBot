"""Put an admin's usage back to zero for a new period, and repeat it until the panel confirms.

A renewal flags the representative and its sub-representatives in the commit that starts the period, so
a panel that is silent afterwards only delays the refill. The usage is saved just before each reset: when
an answer is lost, less usage on the panel than that means the reset arrived and it is not sent again.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgAdminSubscription
from app.services.hand_added import HandAdded, read_hand_added
from app.services.representative_limits import push_family_limits
from app.services.representative_shares import mark_limits_changed, parent_admin_of
from app.services.pg_read_cache import uncached_reads

logger = logging.getLogger(__name__)

REFILL_BATCH = 100


async def queue_refill(session: AsyncSession, pg_usernames: Collection[str]) -> list[str]:
    """Flag these admins for a reset (the caller commits); returns those that were not waiting already."""
    queued = await session.scalars(
        update(PgAdminSubscription)
        .where(PgAdminSubscription.pg_username.in_(list(pg_usernames)), PgAdminSubscription.refill_pending.is_(False))
        .values(refill_pending=True, refill_from_bytes=None)
        .returning(PgAdminSubscription.pg_username)
        .execution_options(synchronize_session=False)
    )
    return [str(name) for name in queued]


async def forget_refill(session: AsyncSession, pg_usernames: Collection[str]) -> None:
    """Drop the flag of admins whose period did not start or that are reset already; the caller commits."""
    if pg_usernames:
        await session.execute(
            update(PgAdminSubscription).where(PgAdminSubscription.pg_username.in_(list(pg_usernames)))
            .values(refill_pending=False, refill_from_bytes=None).execution_options(synchronize_session=False)
        )


async def _used_bytes(pg: Any, pg_username: str) -> int | None:
    """What the admin's counter shows; None when the admin is gone."""
    with uncached_reads():
        gate, admin = await pg.get_admin_gate(pg_username)
    if gate == "missing":
        return None
    if not isinstance(admin, dict):
        raise LookupError(f"panel admin {pg_username} could not be read")
    return max(0, int(admin.get("used_traffic") or 0))


async def refill(
    session: AsyncSession, pg: Any, pg_username: str, *, parent_added: HandAdded | None = None
) -> None:
    """Reset one flagged admin and clear its flag; raises, with the flag kept, when the panel does not confirm.

    ``parent_added`` is what the representative above had by hand before the renewal that empties this counter;
    read here when the caller does not know.
    """
    ending = await _ending_period(session, pg, pg_username, parent_added)
    saved = await session.scalar(
        select(PgAdminSubscription.refill_from_bytes)
        .where(PgAdminSubscription.pg_username == pg_username, PgAdminSubscription.refill_pending.is_(True))
    )
    await session.commit()  # Nothing stays open while the panel answers.
    used = await _used_bytes(pg, pg_username)
    is_done = used is None or (saved is not None and used < saved)
    if not is_done:
        await session.execute(
            update(PgAdminSubscription).where(PgAdminSubscription.pg_username == pg_username)
            .values(refill_from_bytes=used).execution_options(synchronize_session=False)
        )
        await session.commit()
        await pg.reset_admin_usage(pg_username)
    await forget_refill(session, [pg_username])
    if ending is None:
        await session.commit()
        return
    # Not before the counter is empty: a lower limit under the old usage would stop the customers. The
    # sub-representative is lowered here, before its representative's own limit goes up again.
    await session.execute(
        update(PgAdminSubscription).where(PgAdminSubscription.pg_username == pg_username)
        .values(carried_gb=0).execution_options(synchronize_session=False)
    )
    await mark_limits_changed(session, ending.parent, pg_username)
    await session.commit()
    await push_family_limits(session, ending.parent, pg, added=ending.added)


@dataclass(frozen=True, slots=True)
class _EndingPeriod:
    """A sub-representative whose volume for the old period only goes back to its representative."""

    parent: str
    # What the two had by hand, on top of what is recorded.
    added: dict[str, HandAdded]


async def _ending_period(
    session: AsyncSession, pg: Any, pg_username: str, parent_added: HandAdded | None
) -> _EndingPeriod | None:
    parent = await parent_admin_of(session, pg_username)
    period_gb = await session.scalar(
        select(PgAdminSubscription.carried_gb).where(PgAdminSubscription.pg_username == pg_username)
    )
    if parent is None or not period_gb:
        return None
    if parent_added is None:
        parent_added = await read_hand_added(session, pg, parent)
    return _EndingPeriod(parent, {parent: parent_added, pg_username: await read_hand_added(session, pg, pg_username)})


async def finish_pending_refills(session_factory: Callable[[], Any], pg: Any) -> list[str]:
    """Scheduler pass: repeat every refill the panel has not confirmed; returns the admins that are done."""
    async with session_factory() as session:
        names = (await session.scalars(
            select(PgAdminSubscription.pg_username).where(PgAdminSubscription.refill_pending.is_(True))
            .order_by(PgAdminSubscription.id).limit(REFILL_BATCH)
        )).all()
    done: list[str] = []
    for name in names:
        async with session_factory() as session:
            try:
                await refill(session, pg, str(name))
                done.append(str(name))
            except Exception:
                logger.warning("refill of admin %s was not confirmed; will retry", name, exc_info=True)
    return done
