"""Carry out a started bulk job on the panel, a bounded number of users per call.

One worker holds the job's lease. Before each call the step and every user's value are committed as ``sending``.
When the answer is lost the step is not repeated blindly: after ``VERIFY_AFTER`` its users are read again and their
values tell whether the change arrived. The panel changes a step in one transaction, so one user speaks for all.
Users whose service is frozen or held are left out of a time or volume change, because the resume writes back the
values it saved. So are the users of a shop that has no room for more volume (``pg_bulk_volume``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import and_, delete, exists, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgBulkJob, PgBulkStep, ServiceHold, UserService
from app.services.bot_user_admin import sync_service_quota_cache
from app.services.formatting import parse_expire
from app.services.list_query import extract_list_total
from app.services.panel_identity import still_on_panel
from app.services.pasarguard import PasarGuardError, as_list, user_group_ids
from app.services.pg_bulk_jobs import (
    FINISHED,
    GROUP_KINDS,
    KIND_GROUPS_ADD,
    KIND_TIME,
    KIND_VOLUME,
    LISTING,
    OPEN_STATUSES,
    RUNNING,
    STOPPED,
    joined_ids,
    panel_params,
    saved_ids,
)
from app.services.pg_bulk_volume import gives_volume, grant_step, hold_step, release_step
from app.services.service_freeze_guard import frozen_pg_user_ids
from app.services.service_hold_guard import OPEN_STATUSES as OPEN_HOLD_STATUSES

logger = logging.getLogger(__name__)

STEP_USERS = 100
LIST_PAGE = 200
MAX_USERS = 200_000
STEPS_PER_RUN = 20
STEP_PAUSE_SECONDS = 0.2
LEASE = timedelta(minutes=5)
# Longer than the panel client's own timeout, so a request still being worked on has ended.
VERIFY_AFTER = timedelta(seconds=60)
PANEL_ERRORS = (asyncio.TimeoutError, PasarGuardError, httpx.HTTPError)
# Refusals that say "later", not "no".
RETRY_CODES = (408, 425, 429)
REFUSED = "پاسارگارد این تغییر را نپذیرفت"
TOO_MANY = "تعداد کاربران برای یک عملیات بیش از حد است"
SessionFactory = Callable[[], Any]


class _Refused(Exception):
    """The panel answered no; nothing of this call was applied."""


class _TooManyUsers(Exception):
    """More users than one job may cover."""


class _ListChanged(Exception):
    """Users were removed while the list was read; it is read again."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _is_refusal(exc: Exception) -> bool:
    code = getattr(exc, "status_code", None)
    return isinstance(exc, PasarGuardError) and code is not None and 400 <= code < 500 and code not in RETRY_CODES


async def _ask(call: Any) -> Any:
    """Await a panel call; a definite no becomes ``_Refused``, everything else keeps its type."""
    try:
        return await call
    except PasarGuardError as exc:
        if _is_refusal(exc):
            raise _Refused from exc
        raise


async def _set_job(factory: SessionFactory, job_id: int, token: str, *, statuses: tuple[str, ...], **values: Any) -> bool:
    """Change the job while this worker still owns it and it is in one of ``statuses``."""
    async with factory() as session:
        result = await session.execute(
            update(PgBulkJob).where(
                PgBulkJob.id == job_id, PgBulkJob.lease_token == token, PgBulkJob.status.in_(statuses)
            ).values(**values).execution_options(synchronize_session=False)
        )
        await session.commit()
        return result.rowcount == 1


async def _claim(factory: SessionFactory) -> tuple[int, str] | None:
    """Lease the open job, or a stopped one whose last call still has an unknown outcome."""
    unsettled = and_(
        PgBulkJob.status == STOPPED,
        exists().where(PgBulkStep.job_id == PgBulkJob.id, PgBulkStep.state == "sending"),
    )
    free = or_(PgBulkJob.lease_until.is_(None), PgBulkJob.lease_until < _now())
    token = secrets.token_hex(16)
    async with factory() as session:
        job_id = await session.scalar(
            select(PgBulkJob.id).where(or_(PgBulkJob.status.in_(OPEN_STATUSES), unsettled), free)
            .order_by(PgBulkJob.id).limit(1)
        )
        if job_id is None:
            return None
        result = await session.execute(
            update(PgBulkJob).where(PgBulkJob.id == job_id, free).values(lease_token=token, lease_until=_now() + LEASE)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
    return (int(job_id), token) if result.rowcount == 1 else None


async def _load(factory: SessionFactory, job_id: int, token: str) -> PgBulkJob | None:
    async with factory() as session:
        return await session.scalar(select(PgBulkJob).where(PgBulkJob.id == job_id, PgBulkJob.lease_token == token))


async def _matching_user_ids(pg: Any, job: PgBulkJob) -> list[int]:
    """Every user the job covers, oldest first so one created meanwhile does not shift the pages."""
    params = panel_params(job.filter_admin, job.filter_status, job.filter_group)
    ids: dict[int, None] = {}
    total = 0
    for offset in range(0, MAX_USERS, LIST_PAGE):
        data = await _ask(pg.get_users(**params, sort="created_at", limit=LIST_PAGE, offset=offset))
        rows = as_list(data, "users")
        # A user removed between two pages moves the next ones up, and one of them would be passed over.
        if int(extract_list_total(data) or 0) < total:
            raise _ListChanged
        total = int(extract_list_total(data) or 0)
        ids.update((int(row["id"]), None) for row in rows if row.get("id"))
        if len(rows) < LIST_PAGE:
            if len(ids) < total:
                raise _ListChanged
            return list(ids)
    raise _TooManyUsers


async def _save_list(factory: SessionFactory, pg: Any, job: PgBulkJob, token: str) -> None:
    ids = await _matching_user_ids(pg, job)
    async with factory() as session:
        result = await session.execute(
            update(PgBulkJob).where(PgBulkJob.id == job.id, PgBulkJob.lease_token == token, PgBulkJob.status == LISTING)
            .values(status=RUNNING, total=len(ids), waiting=False).execution_options(synchronize_session=False)
        )
        if result.rowcount == 1:
            session.add_all(
                PgBulkStep(job_id=job.id, user_ids=joined_ids(ids[start:start + STEP_USERS]))
                for start in range(0, len(ids), STEP_USERS)
            )
        await session.commit()


async def _untouchable(session: AsyncSession, ids: list[int]) -> set[int]:
    """Users whose service is frozen or held: their time and volume wait for the resume."""
    held = await session.scalars(
        select(UserService.pg_user_id).join(ServiceHold, ServiceHold.service_id == UserService.id)
        .where(UserService.pg_user_id.in_(ids), still_on_panel(), ServiceHold.status.in_(OPEN_HOLD_STATUSES))
    )
    return await frozen_pg_user_ids(session, ids) | {int(uid) for uid in held}


def _present(job: PgBulkJob, user: Mapping[str, Any]) -> int:
    """The value the job changes, 0 when unlimited; for groups, how many of the job's groups are left to change."""
    if job.kind in GROUP_KINDS:
        wanted, present = set(saved_ids(job.group_ids)), set(user_group_ids(user))
        return len(wanted - present if job.kind == KIND_GROUPS_ADD else wanted & present)
    if job.kind == KIND_TIME:
        expires = parse_expire(user.get("expire"))
        return int(expires.timestamp()) if expires else 0
    return int(user.get("data_limit") or 0)


def _would_change(job: PgBulkJob, value: int) -> bool:
    """The panel leaves unlimited users alone, and one whose volume would drop to zero (that means unlimited)."""
    return value > (max(0, -job.amount) if job.kind == KIND_VOLUME else 0)


def _arrived(job: PgBulkJob, before: Mapping[int, int], now: Mapping[int, int]) -> bool | None:
    """Whether a call whose answer was lost took effect; ``None`` when the values do not tell."""
    if job.kind in GROUP_KINDS:
        return not any(now.values())
    same = any(now[uid] == before[uid] for uid in now)
    moved = any(now[uid] == before[uid] + job.amount for uid in now)
    return None if same == moved else moved


async def _live_users(pg: Any, ids: list[int]) -> dict[int, dict[str, Any]]:
    users = as_list(await _ask(pg.list_users_by_ids(ids)), "users")
    wanted = set(ids)
    return {int(user["id"]): user for user in users if int(user.get("id") or 0) in wanted}


async def _live_values(pg: Any, job: PgBulkJob, ids: list[int]) -> dict[int, int]:
    return {uid: _present(job, user) for uid, user in (await _live_users(pg, ids)).items()}


async def _close_step(
    factory: SessionFactory, job: PgBulkJob, step: PgBulkStep, *, state: str, changed: int = 0, uncertain: int = 0
) -> None:
    """End the step and count its users in the same transaction, so a repeat never counts twice."""
    skipped = len(saved_ids(step.user_ids)) - changed - uncertain
    async with factory() as session:
        result = await session.execute(
            update(PgBulkStep).where(PgBulkStep.id == step.id, PgBulkStep.state.in_(("pending", "sending")))
            .values(state=state).execution_options(synchronize_session=False)
        )
        if result.rowcount == 1:
            await session.execute(
                update(PgBulkJob).where(PgBulkJob.id == job.id).values(
                    changed=PgBulkJob.changed + changed, skipped=PgBulkJob.skipped + skipped,
                    uncertain=PgBulkJob.uncertain + uncertain, waiting=False,
                ).execution_options(synchronize_session=False)
            )
        await session.commit()


async def _show_new_values(
    factory: SessionFactory, job: PgBulkJob, step: PgBulkStep, before: Mapping[int, int]
) -> None:
    """Keep the bot's own copy of time and volume in step with the panel."""
    if job.kind in GROUP_KINDS:
        return
    async with factory() as session:
        if gives_volume(job):
            await grant_step(session, step)
        services = await session.scalars(select(UserService).where(UserService.pg_user_id.in_(before), still_on_panel()))
        for service in services:
            value = before[int(service.pg_user_id)] + job.amount
            if job.kind == KIND_TIME:
                sync_service_quota_cache(service, expire_ts=max(1, value))
            else:
                sync_service_quota_cache(service, data_limit_bytes=value)
            if job.amount > 0:
                # Room was added: the next low-time or low-volume alert is due again.
                service.notified_expire = service.notified_expire and job.kind != KIND_TIME
                service.notified_traffic = service.notified_traffic and job.kind == KIND_TIME
        await session.commit()


async def _step_applied(factory: SessionFactory, job: PgBulkJob, step: PgBulkStep, before: dict[int, int]) -> None:
    await _show_new_values(factory, job, step, before)
    await _close_step(factory, job, step, state="done", changed=len(before))


async def _move_step(factory: SessionFactory, step: PgBulkStep, *, source: str, **values: Any) -> bool:
    async with factory() as session:
        result = await session.execute(
            update(PgBulkStep).where(PgBulkStep.id == step.id, PgBulkStep.state == source).values(**values)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        return result.rowcount == 1


async def _take_back(factory: SessionFactory, step: PgBulkStep) -> None:
    """The panel changed nothing: the step waits to be sent again, and its volume is free."""
    async with factory() as session:
        await release_step(session, step)
        await session.commit()
    await _move_step(factory, step, source="sending", state="pending", before=None, sent_at=None)


def _panel_call(pg: Any, job: PgBulkJob, ids: list[int]) -> Any:
    if job.kind in GROUP_KINDS:
        return pg.bulk_change_groups(ids, saved_ids(job.group_ids), add=job.kind == KIND_GROUPS_ADD)
    return pg.bulk_change_users(job.kind, ids, job.amount)


async def _send(factory: SessionFactory, pg: Any, job: PgBulkJob, step: PgBulkStep) -> None:
    ids = saved_ids(step.user_ids)
    users = await _live_users(pg, ids)
    left_out: set[int] = set()
    if job.kind not in GROUP_KINDS:
        async with factory() as session:
            left_out = await _untouchable(session, ids)
    before = {
        uid: value for uid, user in users.items()
        if uid not in left_out and _would_change(job, value := _present(job, user))
    }
    if before and gives_volume(job):
        async with factory() as session:
            no_room = await hold_step(session, job, step, [users[uid] for uid in before])
        before = {uid: value for uid, value in before.items() if uid not in no_room}
    if not before:
        await _close_step(factory, job, step, state="done")
        return
    if not await _move_step(factory, step, source="pending", state="sending", before=json.dumps(before), sent_at=_now()):
        return
    try:
        await _ask(_panel_call(pg, job, list(before)))
    except _Refused:
        await _take_back(factory, step)
        raise
    await _step_applied(factory, job, step, before)


async def _settle(factory: SessionFactory, pg: Any, job: PgBulkJob, step: PgBulkStep) -> bool:
    """Find out what became of a call without an answer; False while it is too early to tell."""
    if step.sent_at is not None and step.sent_at > _now() - VERIFY_AFTER:
        return False
    before = {int(uid): int(value) for uid, value in json.loads(step.before or "{}").items()}
    arrived = _arrived(job, before, await _live_values(pg, job, list(before)))
    if arrived:
        await _step_applied(factory, job, step, before)
    elif arrived is None:
        await _close_step(factory, job, step, state="uncertain", uncertain=len(before))
    else:
        await _take_back(factory, step)
    return True


async def _next_step(factory: SessionFactory, job_id: int) -> PgBulkStep | None:
    """An unanswered step first, then the next one to send."""
    async with factory() as session:
        for state in ("sending", "pending"):
            step = await session.scalar(
                select(PgBulkStep).where(PgBulkStep.job_id == job_id, PgBulkStep.state == state)
                .order_by(PgBulkStep.id).limit(1)
            )
            if step is not None:
                return step
    return None


async def _finish(factory: SessionFactory, job_id: int, token: str) -> None:
    if not await _set_job(factory, job_id, token, statuses=(RUNNING,), status=FINISHED, waiting=False, finished_at=_now()):
        return
    async with factory() as session:
        await session.execute(delete(PgBulkStep).where(PgBulkStep.job_id == job_id, PgBulkStep.state == "done"))
        await session.commit()


async def _advance(factory: SessionFactory, pg: Any, job_id: int, token: str) -> bool:
    """One piece of work; False when there is nothing more to do now."""
    job = await _load(factory, job_id, token)
    if job is None:
        return False
    if job.status == LISTING:
        await _save_list(factory, pg, job, token)
        return True
    step = await _next_step(factory, job_id)
    if step is not None and step.state == "sending":
        return await _settle(factory, pg, job, step)
    if job.status != RUNNING:
        return False
    if step is None:
        await _finish(factory, job_id, token)
        return False
    await _send(factory, pg, job, step)
    return True


async def _run(factory: SessionFactory, pg: Any, job_id: int, token: str) -> None:
    for _ in range(STEPS_PER_RUN):
        await _set_job(factory, job_id, token, statuses=(*OPEN_STATUSES, STOPPED), lease_until=_now() + LEASE)
        if not await _advance(factory, pg, job_id, token):
            return
        await asyncio.sleep(STEP_PAUSE_SECONDS)


async def run_open_job(factory: SessionFactory, pg: Any) -> bool:
    """Move the open job forward; returns whether there was one. The next run continues where this one ended."""
    claimed = await _claim(factory)
    if claimed is None:
        return False
    job_id, token = claimed
    try:
        await _run(factory, pg, job_id, token)
    except (_Refused, _TooManyUsers) as exc:
        logger.warning("bulk job %s stopped", job_id, exc_info=True)
        text = REFUSED if isinstance(exc, _Refused) else TOO_MANY
        await _set_job(factory, job_id, token, statuses=OPEN_STATUSES, status=STOPPED, waiting=False, stop_reason=text,
                       finished_at=_now())
    except _ListChanged:
        logger.info("bulk job %s: users changed while listing; reading again", job_id)
    except PANEL_ERRORS:
        logger.warning("bulk job %s: panel did not answer; will retry", job_id, exc_info=True)
        await _set_job(factory, job_id, token, statuses=OPEN_STATUSES, waiting=True)
    finally:
        await _set_job(factory, job_id, token, statuses=(*OPEN_STATUSES, FINISHED, STOPPED), lease_token=None,
                       lease_until=None)
    return True
