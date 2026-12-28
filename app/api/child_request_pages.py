"""Web pages of sub-representation for sale: the requests made to a representative, and its settings for selling."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.services import child_application_decisions as decisions
from app.services import child_application_desk as desk
from app.services import child_sales as sales
from app.services.child_sales_fields import AUTO_KEY, SALES_FIELDS, SELL_KEY, WARN_KEY
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_toman
from app.services.numbers import parse_bounded_int
from app.services.person_tags import tags_for_ids

logger = logging.getLogger(__name__)

LIST_URL = "/resellers/child-requests"
SALES_URL = "/resellers/child-sales"
PACKAGES_URL = "/resellers/child-plans"
ID_MAX = 2**31 - 1
AMOUNT_MAX = 2**63 - 1
PAGE_MAX = 100_000
FAILED = "انجام نشد؛ چند لحظه بعد دوباره تلاش کنید"
APPROVED = "انجام شد و به خریدار خبر داده شد"
APPLYING = "پاسارگارد هنوز تأیید نکرده است؛ نتیجه خودکار پیگیری می‌شود"
REJECTED, REFUNDED = "درخواست رد شد", "درخواست رد شد و {amount} به کیف پول خریدار برگشت"
SAVED = "ذخیره شد"
SELLING = "روشن شد؛ پلن‌های روشن در ربات شما نمایش داده می‌شوند"
FORBIDDEN = "forbidden"
# Somebody decided it, from the panel: not one of Telegram's accounts.
WEB_REVIEWER = 0


async def _done(session: AsyncSession, url: str, work: Awaitable[str], *, what: str) -> Response:
    """Run one change; the work returns the sentence for the page it goes back to."""
    try:
        key, text = "ok", await work
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=FORBIDDEN) from exc
    except ValueError as exc:
        await rollback_quiet(session)
        key, text = "err", str(exc)
    except Exception:
        logger.exception("sub-representative %s failed", what)
        await rollback_quiet(session)
        key, text = "err", FAILED
    return RedirectResponse(f"{url}?{key}={quote(text, safe='')}", status_code=303)


def _flash(request: Request) -> dict[str, Any]:
    return {"flash_ok": request.query_params.get("ok"), "flash_err": request.query_params.get("err")}


def register_child_request_pages(app: FastAPI, *, render: Callable, require_staff: Callable, get_db: Callable) -> None:
    _register_requests(app, render=render, require_staff=require_staff, get_db=get_db)
    _register_sales(app, render=render, require_staff=require_staff, get_db=get_db)


def _register_requests(app: FastAPI, *, render: Callable, require_staff: Callable, get_db: Callable) -> None:
    @app.get(LIST_URL, response_class=HTMLResponse)
    async def child_requests(
        request: Request, page: int = Query(1, ge=1, le=PAGE_MAX), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        try:
            listing = await desk.request_page(session, staff, page=page)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=FORBIDDEN) from exc
        return render(request, "child_requests.html", {
            "staff": staff, "requests": listing.cards, "pager": listing.pager,
            "person_tags": await tags_for_ids(session, staff, [card.buyer_id for card in listing.cards]), **_flash(request),
        })

    @app.post(LIST_URL + "/{request_id}/approve")
    async def approve_child_request(
        request: Request, request_id: int = Path(gt=0, le=ID_MAX), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        # The cost the page showed; a price that changed since is refused.
        cost = str((await request.form()).get("expected_amount") or "0")

        async def approve() -> str:
            done = await decisions.approve(
                session, staff, request_id, expected_amount=parse_bounded_int(cost, 0, AMOUNT_MAX), reviewer_tg=WEB_REVIEWER
            )
            return APPROVED if done.is_done else APPLYING

        return await _done(session, LIST_URL, approve(), what="approval")

    @app.post(LIST_URL + "/{request_id}/reject")
    async def reject_child_request(
        request_id: int = Path(gt=0, le=ID_MAX), staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db)
    ) -> Response:
        async def reject() -> str:
            refunded = await decisions.reject(session, staff, request_id, reviewer_tg=WEB_REVIEWER)
            return REFUNDED.format(amount=format_toman(refunded, get_settings().currency)) if refunded else REJECTED

        return await _done(session, LIST_URL, reject(), what="rejection")


def _register_sales(app: FastAPI, *, render: Callable, require_staff: Callable, get_db: Callable) -> None:
    @app.get(SALES_URL, response_class=HTMLResponse)
    async def child_sales(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db)
    ) -> Response:
        try:
            state = await sales.sales_state(session, staff)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=FORBIDDEN) from exc
        return render(request, "child_sales.html", {
            "staff": staff, "state": state, "fields": {field.key: field for field in SALES_FIELDS},
            "keys": {"sell": SELL_KEY, "auto": AUTO_KEY, "warn": WARN_KEY}, "terms_max": sales.TERMS_MAX,
            **_flash(request),
        })

    @app.post(SALES_URL + "/on")
    async def turn_child_sales_on(
        staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db)
    ) -> Response:
        async def turn_on() -> str:
            await sales.save_sales(session, staff, {SELL_KEY: "1"})
            return SELLING

        return await _done(session, PACKAGES_URL, turn_on(), what="switch")

    @app.post(SALES_URL)
    async def save_child_sales(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db)
    ) -> Response:
        form = await request.form()

        async def save() -> str:
            # An unticked box is not sent.
            values = {SELL_KEY: str(form.get(SELL_KEY) or "0"), AUTO_KEY: str(form.get(AUTO_KEY) or "0")}
            if form.get(WARN_KEY) is not None:
                values[WARN_KEY] = str(form.get(WARN_KEY))
            await sales.save_sales(session, staff, values)
            await sales.save_terms(session, staff, str(form.get("terms") or ""))
            return SAVED

        return await _done(session, SALES_URL, save(), what="settings")
