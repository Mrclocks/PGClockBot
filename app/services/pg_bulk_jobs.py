"""Bulk changes of time, volume or groups for many panel users: review, start, stop and progress.

Staff first save a draft and see what it covers; only a saved draft can be started, so what runs is what was
reviewed. ``pg_bulk_runner`` then carries it out in the background.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgBulkJob, PgBulkStep
from app.services.formatting import PG_USER_STATUS_FA
from app.services.list_query import extract_list_total
from app.services.numbers import parse_float, parse_int
from app.services.pasarguard import as_list
from app.services.pg_form_numbers import BYTES_PER_GB, number_text
from app.services.pg_role_ceiling import load_creator_ceiling
from app.services.pg_user_list import STATUS_TABS

KIND_TIME = "expire"
KIND_VOLUME = "data_limit"
KIND_GROUPS_ADD = "groups_add"
KIND_GROUPS_REMOVE = "groups_remove"
GROUP_KINDS = (KIND_GROUPS_ADD, KIND_GROUPS_REMOVE)

DRAFT = "draft"
LISTING = "listing"
RUNNING = "running"
FINISHED = "finished"
STOPPED = "stopped"
OPEN_STATUSES = (LISTING, RUNNING)

SECONDS_PER_DAY = 86_400
MAX_DAYS = 3_650
MAX_GIGABYTES = 100_000
# A review older than this may no longer describe the users it would reach.
DRAFT_LIFETIME = timedelta(hours=1)
HISTORY_LIMIT = 10
SUMMARY_MAX = 512
UNCERTAIN_LINKS = 50

OWNER_ONLY = "عملیات گروهی فقط با حساب مالک پاسارگارد انجام می‌شود"
BAD_CHOICE = "نوع تغییر نامعتبر است"
BAD_DAYS = "تعداد روز باید عددی درست بین ۱ تا ۳۶۵۰ باشد"
BAD_VOLUME = "حجم باید بیشتر از صفر و حداکثر ۱۰۰٬۰۰۰ گیگ باشد"
NO_GROUP = "حداقل یک گروه انتخاب کنید"
BAD_FILTER = "گروه یا ادمین انتخاب‌شده در پاسارگارد پیدا نشد"
NO_USERS = "کاربری با این شرط‌ها پیدا نشد"
BUSY = "یک عملیات گروهی در حال اجراست؛ تا پایان آن عملیات تازه‌ای شروع نمی‌شود"
DRAFT_GONE = "این پیش‌نویس دیگر معتبر نیست؛ دوباره بررسی کنید"
NOT_RUNNING = "عملیاتی در حال اجرا نیست"


@dataclass(frozen=True, slots=True)
class BulkChoices:
    """What the form offers: the panel's groups by id and its admins by name."""

    groups: dict[int, str]
    admins: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BulkChange:
    kind: str
    text: str
    amount: int = 0
    group_ids: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class BulkFilter:
    admin: str
    status: str
    group: int | None
    text: str

    def panel_params(self) -> dict[str, Any]:
        return panel_params(self.admin, self.status, self.group)


def panel_params(admin: str | None, status: str | None, group: int | None) -> dict[str, Any]:
    chosen = {"admin": admin, "status": status, "group": group}
    return {name: value for name, value in chosen.items() if value}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def saved_ids(text: str | None) -> list[int]:
    return [int(part) for part in str(text or "").split(",") if part]


def joined_ids(ids: Sequence[int]) -> str:
    return ",".join(str(int(i)) for i in ids)


async def assert_panel_owner(client: Any) -> None:
    """Read the account from the panel now, so a role taken away a moment ago already counts."""
    if not (await load_creator_ceiling(client)).is_owner:
        raise ValueError(OWNER_ONLY)


async def load_choices(client: Any) -> BulkChoices:
    groups = as_list(await client.get_groups_simple(), "groups")
    admins = as_list(await client.get_admins_simple(), "admins")
    return BulkChoices(
        groups={int(g["id"]): str(g.get("name") or g["id"]) for g in groups if g.get("id")},
        admins=tuple(sorted(str(a["username"]) for a in admins if a.get("username"))),
    )


def _typed_amount(kind: str, form: Mapping[str, Any]) -> tuple[int, str]:
    if kind == KIND_TIME:
        try:
            days = parse_float(str(form.get("days") or ""))
        except ValueError:
            raise ValueError(BAD_DAYS) from None
        if not (1 <= days <= MAX_DAYS and days == int(days)):
            raise ValueError(BAD_DAYS)
        return int(days) * SECONDS_PER_DAY, f"{int(days)} روز"
    try:
        gigabytes = parse_float(str(form.get("gigabytes") or ""))
    except ValueError:
        raise ValueError(BAD_VOLUME) from None
    if not 0 < gigabytes <= MAX_GIGABYTES or int(gigabytes * BYTES_PER_GB) == 0:
        raise ValueError(BAD_VOLUME)
    return int(gigabytes * BYTES_PER_GB), f"{number_text(gigabytes)} گیگ"


def parse_change(form: Any, choices: BulkChoices) -> BulkChange:
    """The change a form describes; ``ValueError`` with a safe message when it is not a valid one."""
    what, direction = str(form.get("what") or ""), str(form.get("direction") or "")
    if what not in ("time", "volume", "groups") or direction not in ("add", "remove"):
        raise ValueError(BAD_CHOICE)
    adding = direction == "add"
    if what != "groups":
        kind = KIND_TIME if what == "time" else KIND_VOLUME
        amount, words = _typed_amount(kind, form)
        return BulkChange(kind, f"{words} {'اضافه' if adding else 'کم'} شود", amount if adding else -amount)
    try:
        ids = tuple(sorted({int(str(raw)) for raw in form.getlist("change_groups")}))
    except ValueError:
        raise ValueError(BAD_FILTER) from None
    if not ids:
        raise ValueError(NO_GROUP)
    if any(i not in choices.groups for i in ids):
        raise ValueError(BAD_FILTER)
    names = "، ".join(choices.groups[i] for i in ids)
    kind = KIND_GROUPS_ADD if adding else KIND_GROUPS_REMOVE
    return BulkChange(kind, f"{'افزودن به' if adding else 'حذف از'} گروه {names}", group_ids=ids)


def parse_filter(form: Mapping[str, Any], choices: BulkChoices) -> BulkFilter:
    admin, status = str(form.get("admin") or "").strip(), str(form.get("status") or "").strip()
    raw_group = str(form.get("group") or "").strip()
    try:
        group = parse_int(raw_group) if raw_group else None
    except (ValueError, OverflowError):
        raise ValueError(BAD_FILTER) from None
    unknown = (admin and admin not in choices.admins) or (group is not None and group not in choices.groups)
    if unknown or (status and status not in STATUS_TABS):
        raise ValueError(BAD_FILTER)
    parts = [f"وضعیت {PG_USER_STATUS_FA[status]}"] if status else []
    parts += [f"گروه {choices.groups[group]}"] if group is not None else []
    parts += [f"ادمین {admin}"] if admin else []
    return BulkFilter(admin, status, group, "، ".join(parts) or "همهٔ کاربران")


async def open_job(session: AsyncSession) -> PgBulkJob | None:
    return await session.scalar(select(PgBulkJob).where(PgBulkJob.status.in_(OPEN_STATUSES)).limit(1))


async def current_draft(session: AsyncSession) -> PgBulkJob | None:
    return await session.scalar(
        select(PgBulkJob).where(PgBulkJob.status == DRAFT, PgBulkJob.created_at > _now() - DRAFT_LIFETIME)
        .order_by(PgBulkJob.id.desc()).limit(1)
    )


async def past_jobs(session: AsyncSession) -> list[PgBulkJob]:
    return list(await session.scalars(
        select(PgBulkJob).where(PgBulkJob.status.in_((FINISHED, STOPPED)))
        .order_by(PgBulkJob.id.desc()).limit(HISTORY_LIMIT)
    ))


async def uncertain_user_ids(session: AsyncSession, job_id: int) -> list[int]:
    """The first users of the job to look at by hand, because their panel answer was lost."""
    steps = await session.scalars(
        select(PgBulkStep.user_ids).where(PgBulkStep.job_id == job_id, PgBulkStep.state == "uncertain")
        .order_by(PgBulkStep.id).limit(UNCERTAIN_LINKS)
    )
    return [uid for text in steps for uid in saved_ids(text)][:UNCERTAIN_LINKS]


async def _forget_old_jobs(session: AsyncSession) -> None:
    kept = select(PgBulkJob.id).where(PgBulkJob.status.in_((FINISHED, STOPPED))).order_by(PgBulkJob.id.desc()).limit(
        HISTORY_LIMIT
    )
    await session.execute(delete(PgBulkJob).where(PgBulkJob.status.not_in(OPEN_STATUSES), PgBulkJob.id.not_in(kept)))


async def save_draft(session: AsyncSession, client: Any, form: Any, *, actor: str) -> PgBulkJob:
    """Check the form against the panel, count the users it covers and keep it for review."""
    await assert_panel_owner(client)
    if await open_job(session) is not None:
        raise ValueError(BUSY)
    choices = await load_choices(client)
    change, covered = parse_change(form, choices), parse_filter(form, choices)
    total = extract_list_total(await client.get_users(**covered.panel_params(), limit=1, offset=0))
    if not total:
        raise ValueError(NO_USERS)
    await _forget_old_jobs(session)
    job = PgBulkJob(
        kind=change.kind, amount=change.amount, group_ids=joined_ids(change.group_ids), total=int(total),
        filter_admin=covered.admin or None, filter_status=covered.status or None, filter_group=covered.group,
        summary=f"{change.text} · {covered.text}"[:SUMMARY_MAX], actor=actor[:128],
    )
    session.add(job)
    await session.commit()
    return job


async def start_draft(session: AsyncSession, client: Any, job_id: int, *, reason: str, actor: str) -> PgBulkJob:
    """Hand the reviewed draft to the background runner, once."""
    await assert_panel_owner(client)
    try:
        result = await session.execute(
            update(PgBulkJob).where(
                PgBulkJob.id == job_id, PgBulkJob.status == DRAFT, PgBulkJob.created_at > _now() - DRAFT_LIFETIME
            ).values(status=LISTING, reason=reason, actor=actor[:128])
            .execution_options(synchronize_session=False)
        )
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise ValueError(BUSY) from None
    if result.rowcount != 1:
        raise ValueError(DRAFT_GONE)
    return await session.get(PgBulkJob, job_id, populate_existing=True)


async def discard_draft(session: AsyncSession, job_id: int) -> None:
    await session.execute(delete(PgBulkJob).where(PgBulkJob.id == job_id, PgBulkJob.status == DRAFT))
    await session.commit()


async def stop_job(session: AsyncSession, job_id: int) -> None:
    """Send no further step; users already changed stay changed."""
    result = await session.execute(
        update(PgBulkJob).where(PgBulkJob.id == job_id, PgBulkJob.status.in_(OPEN_STATUSES))
        .values(status=STOPPED, waiting=False, finished_at=func.now()).execution_options(synchronize_session=False)
    )
    await session.commit()
    if result.rowcount != 1:
        raise ValueError(NOT_RUNNING)


def progress(job: PgBulkJob) -> dict[str, Any]:
    """What the progress bar shows; the bar is full only once the job ended."""
    handled = job.changed + job.skipped + job.uncertain
    percent = min(99, handled * 100 // job.total) if job.total else 0
    if job.status == FINISHED:
        percent = 100
    if job.waiting:
        label = "پاسارگارد پاسخ نمی‌دهد؛ خودکار دوباره امتحان می‌شود"
    elif job.status == LISTING:
        label = "در حال خواندن فهرست کاربران"
    else:
        label = "در حال تغییر کاربران"
    return {"id": job.id, "open": job.status in OPEN_STATUSES, "percent": percent, "label": label,
            "waiting": bool(job.waiting), "handled": handled, "total": job.total}
