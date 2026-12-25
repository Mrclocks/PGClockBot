"""Mini App routes for a shop's orders, payments and sales report; thin over ``miniapp_finance``."""

from __future__ import annotations

from fastapi import Depends, FastAPI, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.miniapp_pages import _no_store
from app.api.miniapp_staff_access import ID_MAX, staff_errors, staff_member, valid_id
from app.services.miniapp_finance import orders_page, payments_page, sales_report, void_payment


class VoidBody(BaseModel):
    reason: str = Field("", max_length=500)
    refund: bool = False
    fake: bool = False


def register_miniapp_staff_finance(app: FastAPI, *, get_db) -> None:
    @app.get("/api/mini/staff/orders")
    async def staff_orders(
        request: Request, q: str = Query("", max_length=128), customer: int = Query(0, ge=0, le=ID_MAX),
        before: int = Query(0, ge=0, le=ID_MAX), session: AsyncSession = Depends(get_db),
    ):
        who = await staff_member(session, request)
        async with staff_errors(session, "orders"):
            return _no_store(await orders_page(session, who, search=q, customer_id=customer, before_id=before))

    @app.get("/api/mini/staff/payments")
    async def staff_payments(
        request: Request, q: str = Query("", max_length=128), before: int = Query(0, ge=0, le=ID_MAX),
        session: AsyncSession = Depends(get_db),
    ):
        who = await staff_member(session, request)
        async with staff_errors(session, "payments"):
            return _no_store(await payments_page(session, who, search=q, before_id=before))

    @app.post("/api/mini/staff/payments/{payment_id}/void")
    async def staff_void(payment_id: int, body: VoidBody, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "void payment"):
            state = await void_payment(
                session, who, valid_id(payment_id), reason=body.reason, refund_to_wallet=body.refund, is_fake=body.fake
            )
            return _no_store({"state": state})

    @app.get("/api/mini/staff/report")
    async def staff_report(
        request: Request, period: str = Query("week", max_length=8), session: AsyncSession = Depends(get_db)
    ):
        who = await staff_member(session, request)
        async with staff_errors(session, "report"):
            return _no_store(await sales_report(session, who, period))
