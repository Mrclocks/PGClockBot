"""Put an admin's usage back to zero for a new period, and repeat it until the panel confirms.

A renewal flags the representative and its sub-representatives in the commit that starts the period, so
a panel that is silent afterwards only delays the refill. The usage is saved just before each reset: when
an answer is lost, less usage on the panel than that means the reset arrived and it is not sent again.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgAdminSubscription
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


async def refill(session: AsyncSession, pg: Any, pg_username: str) -> None:
    """Reset one flagged admin and clear its flag; raises, with the flag kept, when the panel does not confirm."""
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
    await session.commit()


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
