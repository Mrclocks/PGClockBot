"""«عملیات گروهی» on panel users in the platform owner's bot: review, start, follow and stop."""

from __future__ import annotations

from typing import Any

from aiogram import F, Router
from aiogram.types import CallbackQuery

from app.bot.pg_actor import PgContext, PgContextMiddleware
from app.bot.pg_entries import PG_USERS_CALLBACK
from app.bot.pg_forms import open_callback
from app.bot.pg_people_forms import BULK_CALLBACK, BULK_FORM, assert_outside_shops
from app.bot.pg_screens import ROOT, Screen, act_with_reason, button, line, show, titled
from app.db.models import PgBulkJob
from app.services import pg_bulk_jobs as jobs
from app.services.action_reasons import log_reasoned_action_as
from app.services.numbers import to_fa_digits
from app.services.web_numbers import display_datetime

router = Router(name="pg_bulk_bot")
router.callback_query.middleware(PgContextMiddleware())

SHOWN_HISTORY = 3
TITLE = "👥 عملیات گروهی"
KIND_NOTES = {
    jobs.KIND_TIME: "کاربرهای بدون تاریخ انقضا، در انتظار اتصال و سرویس‌های متوقف‌شده تغییر نمی‌کنند.",
    jobs.KIND_VOLUME: "کاربرهای با حجم نامحدود و سرویس‌های متوقف‌شده تغییر نمی‌کنند.",
    jobs.KIND_GROUPS_ADD: "کاربرهایی که همین حالا در این گروه‌ها هستند تغییر نمی‌کنند.",
    jobs.KIND_GROUPS_REMOVE: "کاربری که گروه دیگری نداشته باشد، بعد از این کار به هیچ سروری وصل نمی‌شود.",
}
REDUCE_NOTES = {
    jobs.KIND_TIME: "کاربری که زمانش تمام شود همان لحظه منقضی می‌شود.",
    jobs.KIND_VOLUME: "کاربری که حجمش به همین اندازه یا کمتر است هم تغییر نمی‌کند.",
}


def _progress_screen(job: PgBulkJob) -> Screen:
    state = jobs.progress(job)
    lines = [
        line("کار", to_fa_digits(job.summary)), line("وضعیت", state["label"]),
        line("پیشرفت", to_fa_digits(f"{state['handled']} از {state['total']} کاربر ({state['percent']}٪)")),
        "", "کار در پس‌زمینه ادامه دارد. توقف، تغییرهای انجام‌شده را برنمی‌گرداند.",
    ]
    rows = [[button("🔄 تازه کردن", BULK_CALLBACK)], [button("⏹ توقف", f"{ROOT}:bx:{job.id}")]]
    return Screen(titled(TITLE, lines), rows, PG_USERS_CALLBACK)


def _review_screen(draft: PgBulkJob) -> Screen:
    lines = [line("تغییر", to_fa_digits(draft.summary)), line("کاربر با این شرط‌ها", to_fa_digits(draft.total)), "",
             KIND_NOTES[draft.kind]]
    if draft.amount < 0:
        lines.append(REDUCE_NOTES[draft.kind])
    lines.append("این کار برگشت خودکار ندارد.")
    rows = [
        [button(to_fa_digits(f"✅ اجرا برای {draft.total} کاربر"), f"{ROOT}:bs:{draft.id}")],
        [button("✏️ تغییر انتخاب‌ها", f"{ROOT}:bd:{draft.id}")],
    ]
    return Screen(titled(f"{TITLE} › بررسی پیش از اجرا", lines), rows, PG_USERS_CALLBACK)


def _history_line(row: PgBulkJob) -> str:
    parts = [f"{row.changed} تغییر کرد"]
    parts += [f"{row.skipped} بدون تغییر"] if row.skipped else []
    parts += [f"{row.uncertain} نامشخص (در وب‌پنل ببینید)"] if row.uncertain else []
    parts += [row.stop_reason] if row.stop_reason else []
    ended = "تمام شد" if row.status == jobs.FINISHED else "متوقف شد"
    return line(to_fa_digits(row.summary), f"{ended} · {to_fa_digits(' · '.join(parts))} · {display_datetime(row.finished_at)}")


async def bulk_screen(ctx: PgContext) -> Screen:
    """The open job, else the draft under review, else the way to a new one."""
    await ctx.panel_owner()
    job = await jobs.open_job(ctx.session)
    if job is not None:
        return _progress_screen(job)
    draft = await jobs.current_draft(ctx.session)
    if draft is not None:
        return _review_screen(draft)
    history = await jobs.past_jobs(ctx.session)
    lines = ["زمان، حجم یا گروه تعداد زیادی کاربر را یک‌جا تغییر دهید."]
    if history:
        lines += ["", "<b>عملیات قبلی</b>", *map(_history_line, history[:SHOWN_HISTORY])]
    return Screen(titled(TITLE, lines), [[button("➕ عملیات تازه", open_callback(BULK_FORM.key))]], PG_USERS_CALLBACK)


async def _assert_startable(ctx: PgContext, job_id: int) -> Any:
    client = (await ctx.panel_owner()).client
    draft = await jobs.current_draft(ctx.session)
    if draft is None or draft.id != job_id:
        raise ValueError(jobs.DRAFT_GONE)
    # The draft may come from the web panel, which also covers the users of shops.
    await assert_outside_shops(ctx.session, draft.filter_admin)
    return client


async def _start(ctx: PgContext, job_id: int, reason: str) -> str:
    client = await _assert_startable(ctx, job_id)
    job = await jobs.start_draft(ctx.session, client, job_id, reason=reason, actor=ctx.log_actor.label)
    summary, total = job.summary, job.total
    await log_reasoned_action_as(
        ctx.session, ctx.log_actor, action="pg_users_bulk_change", target_type="pg_user", target_id=None,
        reason=f"{reason} — {summary}", amount=total,
    )
    return "عملیات شروع شد و در پس‌زمینه ادامه دارد"


async def _discard(ctx: PgContext, job_id: int) -> Screen:
    await ctx.panel_owner()
    await jobs.discard_draft(ctx.session, job_id)
    return await bulk_screen(ctx)


async def _stop(ctx: PgContext, job_id: int) -> Screen:
    await ctx.panel_owner()
    await jobs.stop_job(ctx.session, job_id)
    return await bulk_screen(ctx)


@router.callback_query(F.data == BULK_CALLBACK)
async def bulk_open(callback: CallbackQuery, ctx: PgContext) -> None:
    await show(callback, ctx, 0, bulk_screen)


@router.callback_query(F.data.startswith(f"{ROOT}:bs:"))
async def bulk_start(callback: CallbackQuery, ctx: PgContext) -> None:
    await act_with_reason(
        callback, ctx, 1, label="علت عملیات گروهی", back=lambda _job_id: BULK_CALLBACK, check=_assert_startable,
        act=_start,
    )


@router.callback_query(F.data.startswith(f"{ROOT}:bd:"))
async def bulk_discard(callback: CallbackQuery, ctx: PgContext) -> None:
    await show(callback, ctx, 1, _discard)


@router.callback_query(F.data.startswith(f"{ROOT}:bx:"))
async def bulk_stop(callback: CallbackQuery, ctx: PgContext) -> None:
    await show(callback, ctx, 1, _stop)
