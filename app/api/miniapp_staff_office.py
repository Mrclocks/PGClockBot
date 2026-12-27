"""Mini App routes of the staff member's own office: the representatives and the shortcuts of the home."""

from __future__ import annotations

from fastapi import Depends, FastAPI, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.miniapp_pages import _no_store
from app.api.miniapp_staff_access import staff_errors, staff_member, valid_id
from app.services.home_shortcuts import MAX_SHORTCUTS
from app.services.miniapp_resellers import (
    children_page,
    forgive_reseller_usage,
    remove_reseller_cap,
    reseller_card,
    reseller_usage,
    resellers_page,
)
from app.services.miniapp_shortcuts import choose_shortcuts, shortcut_choice

PAGE_MAX = 100_000


class ForgiveBody(BaseModel):
    """The two counter values the owner saw the amount for."""
    model_config = ConfigDict(extra="forbid")
    start: StrictInt = Field(ge=0, le=2**63 - 1)
    end: StrictInt = Field(gt=0, le=2**63 - 1)


class ShortcutsBody(BaseModel):
    keys: list[str] = Field(max_length=MAX_SHORTCUTS)


def register_miniapp_staff_office(app: FastAPI, *, get_db) -> None:
    @app.get("/api/mini/staff/resellers")
    async def staff_resellers(
        request: Request, q: str = Query("", max_length=128), sort: str = Query("", max_length=4),
        page: int = Query(1, ge=1, le=PAGE_MAX), session: AsyncSession = Depends(get_db),
    ):
        who = await staff_member(session, request)
        async with staff_errors(session, "resellers"):
            return _no_store(await resellers_page(session, who, sort=sort, page=page, search=q))

    @app.get("/api/mini/staff/resellers/{reseller_id}")
    async def staff_reseller(reseller_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "reseller card"):
            return _no_store(await reseller_card(session, who, valid_id(reseller_id)))

    @app.get("/api/mini/staff/resellers/{reseller_id}/usage")
    async def staff_reseller_usage(reseller_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "reseller usage"):
            return _no_store(await reseller_usage(session, who, valid_id(reseller_id)))

    @app.post("/api/mini/staff/resellers/{reseller_id}/forgive")
    async def staff_forgive(
        reseller_id: int, body: ForgiveBody, request: Request, session: AsyncSession = Depends(get_db)
    ):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "forgive usage"):
            await forgive_reseller_usage(session, who, valid_id(reseller_id), start=body.start, end=body.end)
            return _no_store({"changed": True})

    @app.post("/api/mini/staff/resellers/{reseller_id}/cap-off")
    async def staff_cap_off(reseller_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "remove usage cap"):
            return _no_store({"changed": await remove_reseller_cap(session, who, valid_id(reseller_id))})

    @app.get("/api/mini/staff/children")
    async def staff_children(request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "sub-representatives"):
            return _no_store(await children_page(session, who))

    @app.get("/api/mini/staff/shortcuts")
    async def staff_shortcuts(request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "shortcuts"):
            return _no_store(await shortcut_choice(session, who))

    @app.post("/api/mini/staff/shortcuts")
    async def staff_shortcuts_save(body: ShortcutsBody, request: Request, session: AsyncSession = Depends(get_db)):
        # A choice of tiles changes nothing but this person's own home, so an older window may save it too.
        who = await staff_member(session, request)
        async with staff_errors(session, "save shortcuts"):
            await choose_shortcuts(session, who, body.keys)
            return _no_store({"changed": True})
