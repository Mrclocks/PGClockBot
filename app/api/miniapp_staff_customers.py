"""Mini App routes for a shop's customers and their services: lists, cards and the changes staff make.

Thin over ``miniapp_customers``, ``miniapp_customer_actions`` and ``miniapp_customer_services``; the shop and every
permission come from the signed-in account, never from the request.
"""

from __future__ import annotations

from typing import Literal

from fastapi import Depends, FastAPI, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.miniapp_pages import _no_store, _serialize_service
from app.api.miniapp_staff_access import staff_errors, staff_member, valid_id
from app.api.miniapp_staff_plans import register_miniapp_staff_plans
from app.services.miniapp_customer_actions import (
    change_block,
    change_hold,
    change_points,
    change_wallet,
    create_customer,
    message_customer,
)
from app.services.miniapp_customer_services import (
    ServiceChange,
    assign_service,
    assignable_plans,
    change_service,
    renew_service,
    service_view,
    switch_service,
)
from app.services.miniapp_customers import customer_card, customers_page

_NO_ANSWER = {"error": "upstream_unavailable"}


class ReasonBody(BaseModel):
    reason: str = Field("", max_length=500)


class KeyedBody(ReasonBody):
    """``key`` is made by the window that asks, so sending it twice changes nothing twice."""

    key: str = Field("", max_length=64)


class PurseBody(KeyedBody):
    amount: str = Field("", max_length=24)
    mode: Literal["credit", "debit"]


class SwitchBody(ReasonBody):
    on: bool


class MessageBody(BaseModel):
    text: str = Field("", max_length=4000)
    key: str = Field("", max_length=64)


class NewCustomerBody(BaseModel):
    telegram_id: str = Field("", max_length=24)
    full_name: str = Field("", max_length=255)
    username: str = Field("", max_length=64)


class AssignBody(BaseModel):
    plan_id: int
    key: str = Field("", max_length=64)


class LeftBody(KeyedBody):
    mode: Literal["credit", "debit"]
    days: str = Field("", max_length=12)
    gigabytes: str = Field("", max_length=12)


def _register_reads(app: FastAPI, get_db) -> None:
    @app.get("/api/mini/staff/customers")
    async def staff_customers(
        request: Request, q: str = Query("", max_length=128), only: str = Query("all", max_length=16),
        color: str = Query("", max_length=16), sort: str = Query("", max_length=4), page: str = Query("1", max_length=6),
        session: AsyncSession = Depends(get_db),
    ):
        who = await staff_member(session, request)
        async with staff_errors(session, "customers"):
            return _no_store(await customers_page(
                session, who, search=q, filter_key=only, color=color, sort=sort, page=page
            ))

    @app.get("/api/mini/staff/customers/{customer_id}")
    async def staff_customer(customer_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "customer card"):
            return _no_store(await customer_card(session, who, valid_id(customer_id)))

    @app.get("/api/mini/staff/services/{service_id}")
    async def staff_service(service_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "customer service"):
            view = await service_view(session, who, valid_id(service_id))
            return _no_store({**_serialize_service(view.service, view.info or _NO_ANSWER), **view.details})

    @app.get("/api/mini/staff/assignable-plans")
    async def staff_assignable_plans(request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "assignable plans"):
            return _no_store({"items": await assignable_plans(session, who)})


def _register_purse(app: FastAPI, get_db) -> None:
    @app.post("/api/mini/staff/customers/{customer_id}/wallet")
    async def staff_wallet(
        customer_id: int, body: PurseBody, request: Request, session: AsyncSession = Depends(get_db)
    ):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "wallet"):
            balance = await change_wallet(
                session, who, valid_id(customer_id), amount=body.amount, mode=body.mode, reason=body.reason,
                request_key=body.key,
            )
            return _no_store({"balance": balance})

    @app.post("/api/mini/staff/customers/{customer_id}/points")
    async def staff_points(
        customer_id: int, body: PurseBody, request: Request, session: AsyncSession = Depends(get_db)
    ):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "points"):
            balance = await change_points(
                session, who, valid_id(customer_id), points=body.amount, mode=body.mode, reason=body.reason,
                request_key=body.key,
            )
            return _no_store({"balance": balance})


def _register_people(app: FastAPI, get_db) -> None:
    @app.post("/api/mini/staff/customers")
    async def staff_new_customer(body: NewCustomerBody, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "new customer"):
            return _no_store({"id": await create_customer(
                session, who, telegram_id=body.telegram_id, full_name=body.full_name, username=body.username
            )})

    @app.post("/api/mini/staff/customers/{customer_id}/block")
    async def staff_block(customer_id: int, body: SwitchBody, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "block"):
            changed = await change_block(session, who, valid_id(customer_id), blocked=body.on, reason=body.reason)
            return _no_store({"changed": changed})

    @app.post("/api/mini/staff/customers/{customer_id}/hold")
    async def staff_hold(customer_id: int, body: SwitchBody, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "account hold"):
            await change_hold(session, who, valid_id(customer_id), held=body.on, reason=body.reason)
            return _no_store({"changed": True})

    @app.post("/api/mini/staff/customers/{customer_id}/message")
    async def staff_message(
        customer_id: int, body: MessageBody, request: Request, session: AsyncSession = Depends(get_db)
    ):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "message"):
            sent = await message_customer(session, who, valid_id(customer_id), text=body.text, request_key=body.key)
            return _no_store({"changed": sent})


def _register_services(app: FastAPI, get_db) -> None:
    @app.post("/api/mini/staff/customers/{customer_id}/services")
    async def staff_assign(customer_id: int, body: AssignBody, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "assign service"):
            made = await assign_service(
                session, who, valid_id(customer_id), plan_id=valid_id(body.plan_id), request_key=body.key
            )
            return _no_store({"changed": made})

    @app.post("/api/mini/staff/services/{service_id}/renew")
    async def staff_renew(service_id: int, body: KeyedBody, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "renew"):
            done = await renew_service(session, who, valid_id(service_id), reason=body.reason, request_key=body.key)
            return _no_store({"changed": done})

    @app.post("/api/mini/staff/services/{service_id}/left")
    async def staff_left(service_id: int, body: LeftBody, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "service left"):
            done = await change_service(
                session, who, valid_id(service_id), ServiceChange(body.mode, body.days, body.gigabytes),
                reason=body.reason, request_key=body.key,
            )
            return _no_store({"changed": done})

    @app.post("/api/mini/staff/services/{service_id}/switch")
    async def staff_switch(service_id: int, body: SwitchBody, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "service switch"):
            await switch_service(session, who, valid_id(service_id), on=body.on, reason=body.reason)
            return _no_store({"changed": True})


def register_miniapp_staff_customers(app: FastAPI, *, get_db) -> None:
    _register_reads(app, get_db)
    _register_purse(app, get_db)
    _register_people(app, get_db)
    _register_services(app, get_db)
    register_miniapp_staff_plans(app, get_db=get_db)
