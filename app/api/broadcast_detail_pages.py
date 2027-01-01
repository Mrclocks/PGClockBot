"""The detail page of one group message in a tenant's history: its result, why people were not reached, a resend, and
editing it or taking it back in the chats it reached."""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.broadcast_pages import BroadcastPage, history_labels, message_texts, redirect, schedule_labels, staff_actor
from app.services.broadcast_changes import CHANGE_LABELS, change_view, queue_delete, queue_edit
from app.services.broadcast_failures import FAILURE_KINDS, KIND_UNKNOWN, broadcast_report
from app.services.broadcast_queue import ACTIVE_STATUSES, STATUS_LABELS
from app.services.broadcast_retry import queue_retry, retry_offer
from app.services.numbers import to_fa_digits
from app.services.redact import user_safe_error

DETAIL_TEMPLATE = "broadcast_detail.html"


def register_broadcast_detail_routes(
    app: FastAPI,
    *,
    path: str,
    resolve: Callable[[dict], BroadcastPage],
    guard: Callable,
    render: Callable,
    get_db: Callable,
) -> None:
    """``{path}/history/{id}`` and its resend: the broadcast must belong to the tenant ``resolve`` picks."""

    @app.get(f"{path}/history/{{log_id}}")
    async def broadcast_detail(
        log_id: int, request: Request, staff: dict = Depends(guard), session: AsyncSession = Depends(get_db)
    ) -> Response:
        page = resolve(staff)
        report = await broadcast_report(session, log_id, shop_id=page.shop_id)
        if report is None:
            raise HTTPException(404, "این پیام پیدا نشد")
        return render(
            request,
            DETAIL_TEMPLATE,
            {
                "staff": staff,
                "page_path": page.path,
                "flash_ok": request.query_params.get("ok"),
                "flash_err": request.query_params.get("err"),
                "report": report,
                "audience_label": history_labels([report.log])[int(report.log.id)],
                "message_text": message_texts([report.log])[int(report.log.id)],
                "status_labels": STATUS_LABELS,
                "is_sending": report.log.status in ACTIVE_STATUSES,
                "unknown_kind": FAILURE_KINDS[KIND_UNKNOWN],
                "retry": await retry_offer(session, report.log),
                "change": await change_view(session, report.log),
                "change_labels": CHANGE_LABELS,
                "scheduled_for": schedule_labels([report.log]).get(int(report.log.id), ""),
            },
        )

    @app.post(f"{path}/history/{{log_id}}/retry")
    async def broadcast_retry(
        log_id: int, request: Request, staff: dict = Depends(guard), session: AsyncSession = Depends(get_db)
    ) -> Response:
        page = resolve(staff)
        form = await request.form()
        try:
            resend = await queue_retry(
                session,
                log_id,
                shop_id=page.shop_id,
                include_unknown=form.get("include_unknown") == "1",
                created_by=staff_actor(staff),
            )
        except ValueError as exc:
            await session.rollback()
            return redirect(page, err=user_safe_error(exc))
        return redirect(page, ok=f"ارسال دوباره در صف قرار گرفت: {resend.total} مخاطب")

    @app.post(f"{path}/history/{{log_id}}/take-back")
    async def broadcast_take_back(
        log_id: int, staff: dict = Depends(guard), session: AsyncSession = Depends(get_db)
    ) -> Response:
        page = resolve(staff)
        try:
            change = await queue_delete(session, log_id, shop_id=page.shop_id, created_by=staff_actor(staff))
        except ValueError as exc:
            await session.rollback()
            return _back_to_message(page, log_id, err=user_safe_error(exc))
        return _back_to_message(page, log_id, ok=f"پیام از {to_fa_digits(change.total)} چت پاک می‌شود")

    @app.post(f"{path}/history/{{log_id}}/edit")
    async def broadcast_edit(
        log_id: int, request: Request, staff: dict = Depends(guard), session: AsyncSession = Depends(get_db)
    ) -> Response:
        page = resolve(staff)
        text = str((await request.form()).get("text") or "")
        try:
            change = await queue_edit(session, log_id, shop_id=page.shop_id, text=text, created_by=staff_actor(staff))
        except ValueError as exc:
            await session.rollback()
            return _back_to_message(page, log_id, err=user_safe_error(exc))
        return _back_to_message(page, log_id, ok=f"پیام در {to_fa_digits(change.total)} چت ویرایش می‌شود")


def _back_to_message(page: BroadcastPage, log_id: int, **flash: str) -> RedirectResponse:
    return RedirectResponse(f"{page.path}/history/{int(log_id)}?{urlencode(flash)}", status_code=303)
