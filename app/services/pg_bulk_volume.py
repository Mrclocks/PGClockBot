"""Hold what a bulk volume increase gives the customers of shops, a step at a time.

A shop without room keeps its limit: its users are left out of the step, and the review names it before
the job starts. The volume of a step is held under one key per shop, so an unknown answer, a retry and the
final settlement all find it again.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgBulkJob, PgBulkStep, ResellerProfile, VolumeHold
from app.services.list_query import extract_list_total
from app.services.pg_action_errors import PANEL_FAILURES
from app.services.pg_bulk_jobs import KIND_VOLUME, panel_params
from app.services.pg_user_scope import pg_user_owner_username
from app.services.provision_gate import volume_now
from app.services.volume_allocation import VolumeAllocationError, gated_allocations, hold_volume

logger = logging.getLogger(__name__)

COUNTS_AT_ONCE = 5
NAMES_SHOWN = 20
NO_ROOM = "حجم این نماینده‌ها برای همهٔ کاربرانشان کافی نیست و بخشی از آن‌ها تغییر نمی‌کند"
UNREADABLE_ROOM = "حجم آزاد نماینده‌ها خوانده نشد. کاربران نماینده‌ای که جا ندارد تغییر نمی‌کنند."


def gives_volume(job: PgBulkJob) -> bool:
    return job.kind == KIND_VOLUME and job.amount > 0


def _step_prefix(step: PgBulkStep) -> str:
    return f"bulk:{int(step.id)}:"


async def hold_step(
    session: AsyncSession, job: PgBulkJob, step: PgBulkStep, users: Iterable[Mapping[str, Any]]
) -> set[int]:
    """Hold the step's volume shop by shop; returns the users of shops that have no room for it."""
    by_owner: dict[str, list[Mapping[str, Any]]] = {}
    for user in users:
        by_owner.setdefault(pg_user_owner_username(user), []).append(user)
    shops = (await session.execute(
        select(func.lower(ResellerProfile.pg_admin_username), ResellerProfile.user_id)
        .where(func.lower(ResellerProfile.pg_admin_username).in_(by_owner))
    )).all()
    left_out: set[int] = set()
    for owner, shop_id in shops:
        given = [volume_now(user) for user in by_owner[owner]]
        gain = sum(max(0, now.gain(new_limit=now.limit + job.amount)) for now in given)
        if gain <= 0:
            continue
        try:
            await hold_volume(session, shop_id=int(shop_id), delta_bytes=gain, key=f"{_step_prefix(step)}{shop_id}")
        except VolumeAllocationError as exc:
            logger.info("bulk job %s: users of shop %s are left out: %s", job.id, shop_id, exc.message)
            left_out |= {int(user["id"]) for user in by_owner[owner]}
    await session.commit()
    return left_out


async def grant_step(session: AsyncSession, step: PgBulkStep) -> None:
    """The panel has the step's volume; the caller commits."""
    await session.execute(
        update(VolumeHold).where(VolumeHold.hold_key.startswith(_step_prefix(step)))
        .values(granted_at=func.clock_timestamp(), expires_at=func.clock_timestamp())
        .execution_options(synchronize_session=False)
    )


async def release_step(session: AsyncSession, step: PgBulkStep) -> None:
    """The panel changed nothing; the caller commits."""
    await session.execute(delete(VolumeHold).where(VolumeHold.hold_key.startswith(_step_prefix(step))))


async def room_warning(session: AsyncSession, client: Any, job: PgBulkJob) -> str:
    """What the review says about shops without enough room; empty when there are none."""
    try:
        names = await shops_without_room(session, client, job)
    except PANEL_FAILURES:
        logger.warning("bulk job %s: the shops' room is unreadable", job.id, exc_info=True)
        return UNREADABLE_ROOM
    if not names:
        return ""
    more = f" و {len(names) - NAMES_SHOWN} نمایندهٔ دیگر" if len(names) > NAMES_SHOWN else ""
    return f"{NO_ROOM}: {'، '.join(names[:NAMES_SHOWN])}{more}"


async def shops_without_room(session: AsyncSession, client: Any, job: PgBulkJob) -> list[str]:
    """Panel admins of the shops whose customers this increase would leave out, for the review."""
    if not gives_volume(job):
        return []
    rows = await gated_allocations(session, admins=await client.get_admins())
    names = dict((await session.execute(
        select(ResellerProfile.user_id, ResellerProfile.pg_admin_username)
        .where(ResellerProfile.user_id.in_([shop_id for shop_id, _, _ in rows]))
    )).all())
    await session.commit()
    at_once = asyncio.Semaphore(COUNTS_AT_ONCE)

    async def is_short(name: str, room: int) -> bool:
        async with at_once:
            covered = await client.get_users(
                **{**panel_params(None, job.filter_status, job.filter_group), "admin": name}, limit=1, offset=0
            )
        return int(extract_list_total(covered) or 0) * job.amount > room

    shops = [(str(names[shop_id]).strip(), ceiling - committed) for shop_id, committed, ceiling in rows]
    covered = [(name, room) for name, room in shops if job.filter_admin in (None, "", name)]
    short = await asyncio.gather(*(is_short(name, room) for name, room in covered))
    return sorted(name for (name, _room), hit in zip(covered, short, strict=True) if hit)
