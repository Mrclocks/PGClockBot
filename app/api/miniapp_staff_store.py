"""Mini App routes for what a shop sells and says: switches, plans, gift codes, discounts, group messages, nodes.

Thin over ``miniapp_store``, ``miniapp_plans``, ``miniapp_offers``, ``miniapp_broadcast`` and ``miniapp_nodes``; the
shop and every permission come from the signed-in account, never from the request.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.bounded_body import bounded_body
from app.api.miniapp_pages import _no_store
from app.api.miniapp_staff_access import ID_MAX, staff_errors, staff_member, valid_id
from app.services.guide_media import MAX_PHOTO_BYTES
from app.services.message_buttons import BUTTONS_MAX
from app.services.miniapp_broadcast import (
    PhoneMessage,
    audience_size,
    broadcasts_page,
    send_broadcast,
    stop_broadcast,
    store_photo,
    take_back_broadcast,
)
from app.services.miniapp_nodes import nodes_page, reconnect_node
from app.services.miniapp_offers import (
    NewCode,
    NewDiscount,
    codes_page,
    discounts_page,
    end_discount,
    make_code,
    make_discount,
    switch_code,
)
from app.services.miniapp_plans import copy_plan, edit_plan, plans_page, switch_plan
from app.services.miniapp_store import BROADCAST_PERMISSION, store_page, turn_switch


class OnBody(BaseModel):
    on: bool


class KeyBody(BaseModel):
    """``key`` is made by the window that asks, so sending it twice changes nothing twice."""

    key: str = Field("", max_length=64)


class PlanBody(BaseModel):
    """Only the fields that were changed are sent, as typed."""

    name: str | None = Field(None, max_length=255)
    price: str | None = Field(None, max_length=24)
    days: str | None = Field(None, max_length=12)
    gb: str | None = Field(None, max_length=16)
    sort: str | None = Field(None, max_length=12)


class CodeBody(KeyBody):
    kind: Literal["wallet", "discount"]
    value: str = Field("", max_length=24)
    code: str = Field("", max_length=64)
    max_uses: str = Field("", max_length=8)
    per_user: str = Field("", max_length=8)
    days: str = Field("", max_length=8)
    note: str = Field("", max_length=255)


class DiscountBody(KeyBody):
    title: str = Field("", max_length=128)
    kind: Literal["percent", "amount"]
    value: str = Field("", max_length=24)
    scope: Literal["plan", "category", "fixed", "all"]
    target: int | None = Field(None, ge=1, le=ID_MAX)
    hours: str = Field("", max_length=8)
    notify: bool = False


class BroadcastBody(KeyBody):
    text: str = Field("", max_length=8000)
    segment: str = Field("", max_length=32)
    buttons: list[Annotated[str, Field(max_length=32)]] = Field(default_factory=list, max_length=BUTTONS_MAX)
    photo: str = Field("", max_length=64)


def _register_shop(app: FastAPI, get_db) -> None:
    @app.get("/api/mini/staff/store")
    async def staff_store(request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "store"):
            return _no_store(await store_page(session, who))

    @app.post("/api/mini/staff/store/switches/{code}")
    async def staff_store_switch(code: str, body: OnBody, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "store switch"):
            return _no_store({"changed": await turn_switch(session, who, code, enabled=body.on)})

    @app.get("/api/mini/staff/nodes")
    async def staff_nodes(request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "nodes"):
            return _no_store(await nodes_page(who))

    @app.post("/api/mini/staff/nodes/{node_id}/reconnect")
    async def staff_node_reconnect(node_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "node reconnect"):
            await reconnect_node(session, who, valid_id(node_id))
            return _no_store({"changed": True})


def _register_plans(app: FastAPI, get_db) -> None:
    @app.get("/api/mini/staff/plans")
    async def staff_plans(request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "plans"):
            return _no_store(await plans_page(session, who))

    @app.post("/api/mini/staff/plans/{plan_id}")
    async def staff_plan_edit(plan_id: int, body: PlanBody, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "plan edit"):
            fields = body.model_dump(exclude_none=True)
            return _no_store({"changed": await edit_plan(session, who, valid_id(plan_id), fields)})

    @app.post("/api/mini/staff/plans/{plan_id}/switch")
    async def staff_plan_switch(plan_id: int, body: OnBody, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "plan switch"):
            return _no_store({"changed": await switch_plan(session, who, valid_id(plan_id), on=body.on)})

    @app.post("/api/mini/staff/plans/{plan_id}/copy")
    async def staff_plan_copy(plan_id: int, body: KeyBody, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "plan copy"):
            return _no_store({"changed": await copy_plan(session, who, valid_id(plan_id), request_key=body.key)})


def _register_offers(app: FastAPI, get_db) -> None:
    @app.get("/api/mini/staff/gift-codes")
    async def staff_codes(request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "gift codes"):
            return _no_store(await codes_page(session, who))

    @app.post("/api/mini/staff/gift-codes")
    async def staff_code_new(body: CodeBody, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "new gift code"):
            new = NewCode(**body.model_dump(exclude={"key"}))
            return _no_store({"changed": await make_code(session, who, new, request_key=body.key)})

    @app.post("/api/mini/staff/gift-codes/{code_id}/switch")
    async def staff_code_switch(code_id: int, body: OnBody, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "gift code switch"):
            await switch_code(session, who, valid_id(code_id), on=body.on)
            return _no_store({"changed": True})

    @app.get("/api/mini/staff/discounts")
    async def staff_discounts(request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "discounts"):
            return _no_store(await discounts_page(session, who))

    @app.post("/api/mini/staff/discounts")
    async def staff_discount_new(body: DiscountBody, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "new discount"):
            new = NewDiscount(**body.model_dump(exclude={"key"}))
            return _no_store({"changed": await make_discount(session, who, new, request_key=body.key)})

    @app.post("/api/mini/staff/discounts/{discount_id}/stop")
    async def staff_discount_stop(discount_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "stop discount"):
            return _no_store({"changed": await end_discount(session, who, valid_id(discount_id))})


def _register_broadcasts(app: FastAPI, get_db) -> None:
    @app.get("/api/mini/staff/broadcasts")
    async def staff_broadcasts(request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "broadcasts"):
            return _no_store(await broadcasts_page(session, who))

    @app.get("/api/mini/staff/broadcasts/audience")
    async def staff_audience(
        request: Request, segment: str = Query("", max_length=32), session: AsyncSession = Depends(get_db)
    ):
        who = await staff_member(session, request)
        async with staff_errors(session, "broadcast audience"):
            return _no_store({"count": await audience_size(session, who, segment)})

    @app.post("/api/mini/staff/broadcasts")
    async def staff_broadcast_new(body: BroadcastBody, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "new broadcast"):
            message = PhoneMessage(body.text, body.segment, tuple(body.buttons), body.photo)
            queued = await send_broadcast(session, who, message, request_key=body.key)
            return _no_store({"changed": queued})

    @app.post("/api/mini/staff/broadcasts/photo")
    async def staff_broadcast_photo(request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "broadcast photo"):
            # The permission is checked before the body is read.
            who.require(BROADCAST_PERMISSION)
            return _no_store({"photo": await store_photo(session, who, await bounded_body(request, MAX_PHOTO_BYTES))})

    @app.post("/api/mini/staff/broadcasts/{broadcast_id}/stop")
    async def staff_broadcast_stop(broadcast_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "stop broadcast"):
            return _no_store({"changed": await stop_broadcast(session, who, valid_id(broadcast_id))})

    @app.post("/api/mini/staff/broadcasts/{broadcast_id}/take-back")
    async def staff_broadcast_take_back(broadcast_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "take back broadcast"):
            return _no_store({"chats": await take_back_broadcast(session, who, valid_id(broadcast_id))})


def register_miniapp_staff_store(app: FastAPI, *, get_db) -> None:
    _register_shop(app, get_db)
    _register_plans(app, get_db)
    _register_offers(app, get_db)
    _register_broadcasts(app, get_db)
