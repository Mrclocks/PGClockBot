"""Mini App routes of sub-representation for sale: what customers asked a representative for, and its settings."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import Depends, FastAPI, Query, Request
from pydantic import Field, StrictBool, StrictInt
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.miniapp_children import PAGE_MAX, Body, PricedBody, run_change
from app.api.miniapp_pages import _no_store
from app.api.miniapp_staff_access import staff_errors, staff_member, valid_id
from app.services import miniapp_child_requests as pages
from app.services.child_terms import BUTTON_MAX, TERMS_MAX

BASE = "/api/mini/staff/child-requests"
SALES = "/api/mini/staff/child-sales"


class SalesBody(Body):
    on: StrictBool
    auto: StrictBool
    warn: StrictInt = Field(ge=0, le=365)
    terms: str = Field("", max_length=TERMS_MAX)
    terms_on: StrictBool | None = None
    terms_button: str | None = Field(None, max_length=BUTTON_MAX)
    terms_again: StrictBool | None = None


def register_miniapp_child_requests(app: FastAPI, *, get_db: Callable) -> None:
    @app.get(BASE)
    async def child_requests(
        request: Request, page: int = Query(1, ge=1, le=PAGE_MAX), session: AsyncSession = Depends(get_db)
    ):
        who = await staff_member(session, request)
        async with staff_errors(session, "sub-representative requests"):
            return _no_store(await pages.requests_page(session, who, page=page))

    @app.post(BASE + "/{request_id}/approve")
    async def child_request_approve(request_id: int, body: PricedBody, request: Request, session: AsyncSession = Depends(get_db)):
        return await run_change(session, request, "approve request", lambda s, who: pages.approve(
            s, who, valid_id(request_id), expected_amount=body.expected_amount,
        ))

    @app.post(BASE + "/{request_id}/reject")
    async def child_request_reject(request_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        return await run_change(session, request, "reject request", lambda s, who: pages.reject(s, who, valid_id(request_id)))

    @app.get(SALES)
    async def child_sales(request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "sub-representation sales"):
            return _no_store(await pages.sales_page(session, who))

    @app.post(SALES)
    async def child_sales_save(body: SalesBody, request: Request, session: AsyncSession = Depends(get_db)):
        return await run_change(session, request, "save sales settings", lambda s, who: pages.save_sales(
            s, who, on=body.on, auto=body.auto, warn=body.warn, terms=body.terms,
            terms_on=body.terms_on, terms_button=body.terms_button, terms_again=body.terms_again,
        ))
