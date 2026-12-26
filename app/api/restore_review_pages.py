"""The page the owner lands on after a restore, until the bot and the panel are known to agree."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.error_pages import CustomerErrorText, render_customer_error
from app.services.db_safe import rollback_quiet
from app.services.pasarguard import get_pg
from app.services.redact import user_safe_error
from app.services.restore_decisions import decide, end_review, run_review
from app.services.restore_review import REVIEW_MESSAGE, REVIEW_PATH, read_review

logger = logging.getLogger(__name__)

HOME = "/home"
ALL_DONE = "بررسی تمام شد؛ فروش و کارهای خودکار شروع شد"
FAILED = "انجام نشد: {reason}"
WAITING = CustomerErrorText(title="کمی صبر کنید", message=REVIEW_MESSAGE, tone="warn", watermark="!")


def _is_owner(staff: dict[str, Any]) -> bool:
    from app.services.platform_identity import is_explicit_owner_staff  # as in require_admin: pulls in the org layer

    return staff.get("role") == "admin" and is_explicit_owner_staff(staff)


def _back(*, ok: str = "", err: str = "") -> RedirectResponse:
    query = f"?err={quote(err)}" if err else f"?ok={quote(ok)}" if ok else ""
    return RedirectResponse(REVIEW_PATH + query, status_code=303)


def _finished() -> RedirectResponse:
    return RedirectResponse(f"{HOME}?ok={quote(ALL_DONE)}", status_code=303)


def register_restore_review_pages(app: FastAPI, *, render: Callable, require_staff: Callable, get_db: Callable) -> None:
    async def require_owner(staff: dict = Depends(require_staff)) -> dict:
        if not _is_owner(staff):
            raise HTTPException(403)
        return staff

    @app.get(REVIEW_PATH, response_class=HTMLResponse)
    async def restore_review_page(request: Request, staff: dict = Depends(require_staff)) -> Response:
        review = read_review()
        if review is None:
            return RedirectResponse(HOME, status_code=303)
        if not _is_owner(staff):
            return render_customer_error(request, status_code=503, text=WAITING)
        return render(request, "restore_review.html", {
            "staff": staff, "questions": review.get("questions") or [], "is_checked": "questions" in review,
            "panel_down": bool(review.get("panel_down")), "carried": review.get("carried") or {},
            "has_facts": bool(review.get("facts")),
        })

    @app.post(REVIEW_PATH + "/check")
    async def restore_review_check(_owner: dict = Depends(require_owner), session: AsyncSession = Depends(get_db)) -> Response:
        return _finished() if await run_review(session, get_pg()) else _back()

    @app.post(REVIEW_PATH + "/finish")
    async def restore_review_finish(_owner: dict = Depends(require_owner), session: AsyncSession = Depends(get_db)) -> Response:
        await end_review(session)
        return _finished()

    @app.post(REVIEW_PATH + "/decide")
    async def restore_review_decide(
        request: Request, _owner: dict = Depends(require_owner), session: AsyncSession = Depends(get_db)
    ) -> Response:
        form = await request.form()
        try:
            is_over = await decide(session, get_pg(), str(form.get("key") or ""), str(form.get("choice") or ""))
        except ValueError as exc:
            await rollback_quiet(session)
            return _back(err=str(exc))
        except Exception as exc:
            # The question stays open and every step may run again, so the owner simply repeats it.
            logger.exception("restore review: a decision was not carried out")
            await rollback_quiet(session)
            return _back(err=FAILED.format(reason=user_safe_error(exc)))
        return _finished() if is_over else _back(ok="انجام شد")
