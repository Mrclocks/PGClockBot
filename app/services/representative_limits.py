"""Bring the panel's admin limits in line with how a family's volume and users are split.

Every change of a share commits the new split first and flags the admins it touches
(``mark_limits_changed``); this module then writes the limits and clears the flag. Limits are always
lowered before any is raised, so the family never holds more than the parent bought, even when the
panel stops answering half-way. A row changed again meanwhile keeps its flag and is written again;
writing the same limit twice changes nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgAdminSubscription
from app.services.billing import GB
from app.services.pg_quota import extract_admin_capacity
from app.services.representative_shares import (
    child_admins_of,
    limits_pending,
    panel_limits_of,
    parent_admin_of,
)

logger = logging.getLogger(__name__)

PUSH_ROUNDS = 3
PENDING_BATCH = 100


@dataclass(slots=True)
class _Target:
    """One admin's wanted limits (bytes, users; 0 is unlimited) next to what the panel has."""

    pg_username: str
    version: int
    is_child: bool
    data_limit: int
    max_users: int
    live_data_limit: int = 0
    live_max_users: int = 0
    overrides: dict[str, Any] = field(default_factory=dict)

    def read(self, admin: dict[str, Any]) -> None:
        role = admin.get("role") if isinstance(admin.get("role"), dict) else None
        self.live_data_limit, self.live_max_users = extract_admin_capacity(admin, role)
        raw = admin.get("permission_overrides")
        self.overrides = {k: v for k, v in raw.items() if v is not None} if isinstance(raw, dict) else {}


def _smaller(first: int, second: int) -> int:
    """The tighter of two limits, where 0 is unlimited."""
    return min(first, second) if first and second else first or second


def limits_payload(data_limit: int, max_users: int, overrides: dict[str, Any], *, clear_users: bool = False) -> dict[str, Any]:
    """Panel fields for the limits; 0 leaves an axis alone unless ``clear_users`` removes the user cap.

    PasarGuard replaces ``permission_overrides`` as a whole, so the other keys are carried over.
    """
    payload: dict[str, Any] = {}
    if data_limit > 0:
        payload["data_limit"] = int(data_limit)
    if max_users > 0:
        payload["max_users"] = int(max_users)
        payload["permission_overrides"] = {**overrides, "max_users": int(max_users)}
    elif clear_users and "max_users" in overrides:
        payload["permission_overrides"] = {k: v for k, v in overrides.items() if k != "max_users"}
    return payload


async def _pending_targets(session: AsyncSession, parent: str) -> list[_Target]:
    names = [parent, *await child_admins_of(session, parent)]
    subs = (await session.scalars(
        select(PgAdminSubscription).where(PgAdminSubscription.pg_username.in_(names), limits_pending())
        .order_by(PgAdminSubscription.id).execution_options(populate_existing=True)
    )).all()
    targets = []
    for sub in subs:
        limits = await panel_limits_of(session, sub)
        targets.append(_Target(
            str(sub.pg_username), int(sub.limits_version), is_child=sub.pg_username != parent,
            data_limit=limits.gb * int(GB), max_users=limits.users,
        ))
    # Ends the read transaction: nothing stays open while the panel is called.
    await session.commit()
    return targets


async def _lower(pg: Any, target: _Target) -> None:
    """Write only what gets tighter; raising waits until every limit of the family is lowered."""
    data_limit = _smaller(target.data_limit, target.live_data_limit)
    max_users = _smaller(target.max_users, target.live_max_users)
    if (data_limit, max_users) == (target.live_data_limit, target.live_max_users):
        return
    await pg.modify_admin(target.pg_username, limits_payload(data_limit, max_users, target.overrides))
    target.live_data_limit, target.live_max_users = data_limit, max_users
    if max_users:
        target.overrides = {**target.overrides, "max_users": max_users}


async def _settle(pg: Any, target: _Target) -> None:
    if (target.data_limit or target.live_data_limit, target.max_users) == (target.live_data_limit, target.live_max_users):
        return
    payload = limits_payload(target.data_limit, target.max_users, target.overrides, clear_users=target.is_child)
    if payload:
        await pg.modify_admin(target.pg_username, payload)


async def confirm_limits(session: AsyncSession, pg_username: str, version: int) -> None:
    """Record that the panel has the limits of ``version``; a newer change keeps the row flagged."""
    await session.execute(
        update(PgAdminSubscription)
        .where(PgAdminSubscription.pg_username == pg_username, PgAdminSubscription.limits_version == int(version))
        .values(limits_applied_version=int(version))
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def _push_once(session: AsyncSession, pg: Any, targets: list[_Target]) -> None:
    for target in targets:
        admin = await pg.get_admin(target.pg_username)
        if not isinstance(admin, dict) or not admin:
            raise LookupError(f"panel admin {target.pg_username} could not be read")
        target.read(admin)
    for target in targets:
        await _lower(pg, target)
    for target in targets:
        await _settle(pg, target)
        await confirm_limits(session, target.pg_username, target.version)


async def push_family_limits(session: AsyncSession, parent: str, pg: Any | None = None) -> bool:
    """Write the flagged limits of one parent and its sub-representatives; False when some are left.

    Failures are logged, never raised: the flags stay and ``push_pending_limits`` retries them.
    """
    if pg is None:
        from app.services.pasarguard import get_pg  # looked up per call, so a rebuilt client is used

        pg = get_pg()
    for _round in range(PUSH_ROUNDS):
        targets = await _pending_targets(session, parent)
        if not targets:
            return True
        try:
            await _push_once(session, pg, targets)
        except Exception:
            logger.warning("limits of the family of %s were not confirmed; will retry", parent, exc_info=True)
            return False
    return not await _pending_targets(session, parent)


async def push_pending_limits(session_factory: Callable[[], Any], pg: Any) -> list[str]:
    """Scheduler pass: write every flagged limit; returns the parents that are done."""
    async with session_factory() as session:
        names = (await session.scalars(
            select(PgAdminSubscription.pg_username).where(limits_pending())
            .order_by(PgAdminSubscription.updated_at, PgAdminSubscription.id).limit(PENDING_BATCH)
        )).all()
        parents = dict.fromkeys([await parent_admin_of(session, name) or str(name) for name in names])
    done: list[str] = []
    for parent in parents:
        async with session_factory() as session:
            try:
                if await push_family_limits(session, parent, pg):
                    done.append(parent)
            except Exception:
                logger.exception("pushing the limits of %s failed", parent)
    return done
