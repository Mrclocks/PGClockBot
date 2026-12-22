"""«عملیات گروهی» on panel users: choose, review, start and follow a change of time, volume or groups."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import pg_pages
from app.api.pg_route_support import back_to, panel_error_text
from app.services import pg_bulk_jobs as jobs
from app.services.action_reasons import ReasonRequired, log_reasoned_action, reason_from_form
from app.services.formatting import PG_USER_STATUS_FA
from app.services.pasarguard import PasarGuardError
from app.services.pg_user_list import STATUS_TABS
from app.services.pg_user_scope import is_full_pg_owner
from app.services.pg_user_sort import PG_USERS_PATH
from app.services.shop_scope import is_platform_admin, resolve_shop_scope_id
from app.services.staff_audit import actor_from_staff

BULK_PATH = "/pg/users/bulk"
FAILURES = (ReasonRequired, ValueError, PasarGuardError)


def may_run_bulk_changes(staff: dict) -> bool:
    """Only the platform's own account, and only while it is the PasarGuard owner."""
    return is_platform_admin(staff) and is_full_pg_owner(staff)


def _actor(staff: dict) -> str:
    return actor_from_staff(staff, shop_id=resolve_shop_scope_id(staff)).label


async def _page_context(session: AsyncSession) -> dict:
    """The open job, else the draft under review, else the form; the panel is read only for the form."""
    job = await jobs.open_job(session)
    draft = None if job else await jobs.current_draft(session)
    history = await jobs.past_jobs(session)
    context = {
        "job": job, "progress": jobs.progress(job) if job else None, "draft": draft, "history": history,
        "uncertain_ids": await jobs.uncertain_user_ids(session, history[0].id) if history else [],
        "choices": None, "flash_err": "",
        "statuses": [(key, PG_USER_STATUS_FA[key]) for key in STATUS_TABS],
    }
    await session.commit()  # The panel is read next; no transaction stays open meanwhile.
    if job is None and draft is None:
        try:
            context["choices"] = await jobs.load_choices(pg_pages.get_pg())
        except (ValueError, PasarGuardError) as exc:
            context["flash_err"] = panel_error_text(exc)
    return context


def register_pg_user_bulk_pages(app: FastAPI, *, render: Callable, require_pg_perm: Callable, get_db: Callable) -> None:
    # The admins page key is the one no shop, representative or limited staff account can hold.
    require_owner_page = require_pg_perm("pg_admins")

    @app.get(BULK_PATH, response_class=HTMLResponse)
    async def pg_user_bulk_page(
        request: Request,
        ok: str = "",
        err: str = "",
        staff: dict = Depends(require_owner_page),
        session: AsyncSession = Depends(get_db),
    ):
        if not may_run_bulk_changes(staff):
            return back_to(PG_USERS_PATH, err=jobs.OWNER_ONLY)
        context = await _page_context(session)
        context["flash_err"] = err or context["flash_err"]
        return render(request, "pg_user_bulk.html", {**context, "staff": staff, "flash_ok": ok, "active": "pg_users"})

    @app.get(f"{BULK_PATH}/status")
    async def pg_user_bulk_status(
        staff: dict = Depends(require_owner_page), session: AsyncSession = Depends(get_db)
    ) -> JSONResponse:
        job = await jobs.open_job(session) if may_run_bulk_changes(staff) else None
        return JSONResponse(jobs.progress(job) if job else {"open": False}, headers={"Cache-Control": "no-store"})

    @app.post(BULK_PATH)
    async def pg_user_bulk_review(
        request: Request, staff: dict = Depends(require_owner_page), session: AsyncSession = Depends(get_db)
    ) -> RedirectResponse:
        if not may_run_bulk_changes(staff):
            return back_to(PG_USERS_PATH, err=jobs.OWNER_ONLY)
        try:
            await jobs.save_draft(session, pg_pages.get_pg(), await request.form(), actor=_actor(staff))
        except FAILURES as exc:
            return back_to(BULK_PATH, err=panel_error_text(exc))
        return back_to(BULK_PATH)

    @app.post(BULK_PATH + "/{job_id:int}/start")
    async def pg_user_bulk_start(
        job_id: int, request: Request, staff: dict = Depends(require_owner_page),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        if not may_run_bulk_changes(staff):
            return back_to(PG_USERS_PATH, err=jobs.OWNER_ONLY)
        try:
            reason = reason_from_form(await request.form())
            job = await jobs.start_draft(session, pg_pages.get_pg(), job_id, reason=reason, actor=_actor(staff))
            summary, total = job.summary, job.total
        except FAILURES as exc:
            return back_to(BULK_PATH, err=panel_error_text(exc))
        await log_reasoned_action(
            session, staff, action="pg_users_bulk_change", target_type="pg_user", target_id=None,
            reason=f"{reason} — {summary}", amount=total,
        )
        return back_to(BULK_PATH)

    @app.post(BULK_PATH + "/{job_id:int}/discard")
    async def pg_user_bulk_discard(
        job_id: int, staff: dict = Depends(require_owner_page), session: AsyncSession = Depends(get_db)
    ) -> RedirectResponse:
        if not may_run_bulk_changes(staff):
            return back_to(PG_USERS_PATH, err=jobs.OWNER_ONLY)
        await jobs.discard_draft(session, job_id)
        return back_to(BULK_PATH)

    @app.post(BULK_PATH + "/{job_id:int}/stop")
    async def pg_user_bulk_stop(
        job_id: int, staff: dict = Depends(require_owner_page), session: AsyncSession = Depends(get_db)
    ) -> RedirectResponse:
        if not may_run_bulk_changes(staff):
            return back_to(PG_USERS_PATH, err=jobs.OWNER_ONLY)
        try:
            await jobs.stop_job(session, job_id)
        except ValueError as exc:
            return back_to(BULK_PATH, err=panel_error_text(exc))
        return back_to(BULK_PATH, ok="عملیات متوقف شد؛ کاربرهایی که تغییر کرده‌اند همان‌طور می‌مانند")
