"""«اعتماد مشتریان» pages: who a shop trusts with receipts, why, and the changes staff may make.

The shop comes from the signed-in staff only. Seeing needs ``payments``; every change needs
``trust_adjust``. Rules live in ``app.services.customer_trust``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser
from app.services import customer_trust as trust
from app.services.authz import authz_from_staff, can_shop
from app.services.customer_row import LOW_TRUST
from app.services.db_safe import rollback_quiet
from app.services.list_query import build_list_pager, normalize_search_q, parse_list_page
from app.services.person_tags import tags_of
from app.services.receipt_reject_reasons import reasons_shop
from app.services.shop_manual_adjust import (
    ManualAdjustError,
    new_request_key,
    parse_reason,
    parse_request_key,
    parse_whole_number,
)
from app.services.staff_audit import actor_from_staff
from app.services.trust_limits import block_after_fakes

PAGE = "/trust"
SEARCH_MAX = 64
# Far past any real list; a larger number would not fit the query's offset.
PAGE_MAX = 100_000
# Fixed result messages; the address carries only the code, never text to show.
RESULTS = {
    "reversed": "اثر این مورد برگردانده شد.",
    "adjusted": "امتیاز اعتماد تغییر کرد.",
    "fake": "رسید جعلی ثبت شد و امتیاز اعتماد مشتری کم شد.",
}
DIRECTIONS = {"up": 1, "down": -1}


def _shop_of(staff: dict) -> int | None:
    try:
        return reasons_shop(staff)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None


def _customer_page(user_id: int, code: str) -> RedirectResponse:
    return RedirectResponse(f"{PAGE}/{int(user_id)}?ok={code}", status_code=303)


def _parse_delta(direction: str, points: str) -> int:
    if direction not in DIRECTIONS:
        raise ManualAdjustError("نوع تغییر را انتخاب کنید")
    return DIRECTIONS[direction] * parse_whole_number(points, low=1, high=trust.ADJUST_MAX, label="امتیاز")


async def _list_context(request: Request, session: AsyncSession, shop_id: int | None) -> dict[str, object]:
    params = request.query_params
    level = params.get("level") if params.get("level") in trust.LEVEL_LABELS else ""
    query = normalize_search_q(params.get("q"))[:SEARCH_MAX]
    page = min(parse_list_page(params.get("page")), PAGE_MAX)
    rows, total = await trust.list_customers(session, shop_id, level=level or "", query=query, page=page)
    return {
        "rows": rows, "level": level, "q": query, "levels": trust.LEVEL_LABELS,
        "counts": await trust.level_counts(session, shop_id),
        "report": await trust.reason_report(session, shop_id), "report_days": trust.REPORT_DAYS,
        "pager": build_list_pager(page=page, page_size=trust.PAGE_SIZE, fetched=len(rows), total=total),
    }


async def _customer_context(session: AsyncSession, shop_id: int | None, user: BotUser) -> dict[str, object]:
    return {
        "customer": user,
        "trust": await trust.trust_of(session, shop_id, int(user.id)),
        "events": await trust.history(session, shop_id, int(user.id)),
        "fakes_elsewhere": await trust.fakes_elsewhere(session, int(user.id)) if shop_id is None else 0,
        "adjust_max": trust.ADJUST_MAX, "nonce": new_request_key(),
        "now": datetime.now(timezone.utc),
    }


def register_trust_pages(
    app: FastAPI,
    *,
    render: Callable[..., HTMLResponse],
    require_perm: Callable[[str], Callable[..., object]],
    get_db: Callable[..., object],
) -> None:
    require_view = require_perm(trust.VIEW_PERMISSION)
    require_change = require_perm(trust.ADJUST_PERMISSION)

    async def customer_page(
        request: Request, session: AsyncSession, staff: dict, user_id: int, error: str | None = None
    ) -> HTMLResponse:
        shop_id = _shop_of(staff)
        try:
            user = await trust.viewable_customer(session, shop_id, user_id)
        except trust.TrustError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        context = await _customer_context(session, shop_id, user) | {
            "staff": staff, "can_change": can_shop(authz_from_staff(staff), trust.ADJUST_PERMISSION), "flash_err": error,
            "flash_ok": None if error else RESULTS.get(request.query_params.get("ok") or ""),
        }
        return render(request, "trust_customer.html", context, status_code=400 if error else 200)

    async def change(
        request: Request, session: AsyncSession, staff: dict, user_id: int, code: str, work: Awaitable[None]
    ):
        try:
            await work
            await session.commit()
        except (trust.TrustError, ManualAdjustError) as exc:
            await rollback_quiet(session)
            return await customer_page(request, session, staff, user_id, error=str(exc))
        return _customer_page(user_id, code)

    @app.get(PAGE, response_class=HTMLResponse)
    async def trust_list(
        request: Request, staff: dict = Depends(require_view), session: AsyncSession = Depends(get_db)
    ) -> HTMLResponse:
        context = await _list_context(request, session, _shop_of(staff))
        tags = await tags_of(session, staff, [row.user for row in context["rows"]])
        # The page is about trust: its own column says it, so the tag names only what else sets the person apart.
        others = {user_id: [word for word in words if word.text != LOW_TRUST] for user_id, words in tags.items()}
        return render(request, "trust.html", context | {"staff": staff, "person_tags": others})

    @app.get(PAGE + "/{user_id}", response_class=HTMLResponse)
    async def trust_customer(
        user_id: int, request: Request, staff: dict = Depends(require_view), session: AsyncSession = Depends(get_db)
    ) -> HTMLResponse:
        return await customer_page(request, session, staff, user_id)

    @app.post(PAGE + "/{user_id}/adjust")
    async def trust_adjust(
        user_id: int, request: Request, direction: str = Form(""), points: str = Form(""), note: str = Form(""),
        nonce: str = Form(""), staff: dict = Depends(require_change), session: AsyncSession = Depends(get_db),
    ):
        shop_id = _shop_of(staff)

        async def work() -> None:
            await trust.adjust(
                session, shop_id, user_id, _parse_delta(direction, points), note=parse_reason(note),
                request_key=parse_request_key(nonce), actor=actor_from_staff(staff, shop_id=shop_id),
            )

        return await change(request, session, staff, user_id, "adjusted", work())

    @app.post(PAGE + "/{user_id}/events/{event_id}/reverse")
    async def trust_reverse(
        user_id: int, event_id: int, request: Request, note: str = Form(""),
        staff: dict = Depends(require_change), session: AsyncSession = Depends(get_db),
    ):
        shop_id = _shop_of(staff)

        async def work() -> None:
            await trust.reverse_event(
                session, shop_id, user_id, event_id, note=parse_reason(note),
                actor=actor_from_staff(staff, shop_id=shop_id),
            )

        return await change(request, session, staff, user_id, "reversed", work())

    @app.post("/payments/{payment_id}/fake")
    async def payment_fake(
        payment_id: int, staff: dict = Depends(require_change), session: AsyncSession = Depends(get_db)
    ) -> RedirectResponse:
        shop_id = _shop_of(staff)
        try:
            user_id = await trust.flag_fake(session, shop_id, payment_id, actor_from_staff(staff, shop_id=shop_id))
            await block_after_fakes(session, shop_id, user_id)
            await session.commit()
        except trust.TrustError as exc:
            await rollback_quiet(session)
            return RedirectResponse(f"/finance?tab=payments&err={quote(str(exc))}", status_code=303)
        return _customer_page(user_id, "fake")
