"""Mini App routes of «زیرمجموعه‌ها»: a representative's own sub-representatives, their card and every change of it."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.miniapp_pages import _no_store
from app.api.miniapp_staff_access import ID_MAX, staff_errors, staff_member, valid_id
from app.services import miniapp_children as children
from app.services.miniapp_staff import MiniStaff

PAGE_MAX = 100_000
NUMBER_MAX = 10**9
BASE = "/api/mini/staff/children"
ONE = BASE + "/{child_id}"


GroupId = Annotated[int, Field(strict=True, gt=0, le=ID_MAX)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PricedBody(Body):
    # The price the window showed; none where nothing is charged.
    expected_amount: StrictInt | None = Field(None, ge=0, le=2**63 - 1)


class ShareBody(PricedBody):
    gb: StrictInt = Field(ge=0, le=NUMBER_MAX)
    users: StrictInt = Field(ge=0, le=NUMBER_MAX)
    # On top of ``gb`` until the parent renews; left out, it stays as it is.
    period_gb: StrictInt | None = Field(None, ge=0, le=NUMBER_MAX)


class RenewBody(PricedBody):
    plan: StrictInt = Field(gt=0, le=ID_MAX)
    # The renewal the window was opened for, so a repeated touch renews once.
    generation: StrictInt = Field(ge=0, le=ID_MAX)


class NewChildBody(PricedBody):
    # Either a package, or volume and users by hand.
    plan: StrictInt | None = Field(None, gt=0, le=ID_MAX)
    gb: StrictInt = Field(0, ge=0, le=NUMBER_MAX)
    users: StrictInt = Field(0, ge=0, le=NUMBER_MAX)
    key: str = Field(min_length=16, max_length=64)
    username: str = Field(min_length=3, max_length=64)
    groups: list[GroupId] = Field(default_factory=list, max_length=200)


class EndBody(Body):
    days: StrictInt | None = Field(None, ge=1, le=3650)


class GroupsBody(Body):
    groups: list[GroupId] = Field(min_length=1, max_length=200)


class PermissionsBody(Body):
    permissions: list[str] = Field(max_length=100)


class SwitchBody(Body):
    on: StrictBool


class ReasonBody(Body):
    reason: str = Field(min_length=3, max_length=300)


Change = Callable[[AsyncSession, MiniStaff], Awaitable[dict[str, Any]]]


async def run_change(session: AsyncSession, request: Request, what: str, change: Change) -> Any:
    who = await staff_member(session, request, fresh=True)
    async with staff_errors(session, what):
        return _no_store(await change(session, who))


def register_miniapp_children(app: FastAPI, *, get_db) -> None:
    _register_reading(app, get_db)
    _register_sharing(app, get_db)
    _register_access(app, get_db)


def _register_reading(app: FastAPI, get_db) -> None:
    @app.get(BASE)
    async def children_list(
        request: Request, page: int = Query(1, ge=1, le=PAGE_MAX), session: AsyncSession = Depends(get_db)
    ):
        who = await staff_member(session, request)
        async with staff_errors(session, "sub-representatives"):
            return _no_store(await children.children_page(session, who, page=page))

    @app.get(BASE + "/new")
    async def children_new(request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "new sub-representative"):
            return _no_store(await children.new_child(session, who))

    @app.get(ONE)
    async def children_card(child_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "sub-representative card"):
            return _no_store(await children.child_card(session, who, valid_id(child_id)))


def _register_sharing(app: FastAPI, get_db) -> None:
    @app.post(BASE)
    async def children_create(body: NewChildBody, request: Request, session: AsyncSession = Depends(get_db)):
        return await run_change(session, request, "create sub-representative", lambda s, who: children.create_child(
            s, who, username=body.username, gb=body.gb, users=body.users, groups=body.groups,
            expected_amount=body.expected_amount, request_key=body.key, package_id=body.plan,
        ))

    @app.post(ONE + "/share")
    async def children_share(child_id: int, body: ShareBody, request: Request, session: AsyncSession = Depends(get_db)):
        return await run_change(session, request, "change share", lambda s, who: children.change_share(
            s, who, valid_id(child_id), gb=body.gb, users=body.users, expected_amount=body.expected_amount, period_gb=body.period_gb,
        ))

    @app.post(ONE + "/renew")
    async def children_renew(child_id: int, body: RenewBody, request: Request, session: AsyncSession = Depends(get_db)):
        return await run_change(session, request, "renew sub-representative", lambda s, who: children.renew(
            s, who, valid_id(child_id), package_id=body.plan, generation=body.generation, expected_amount=body.expected_amount,
        ))

    @app.post(ONE + "/take-back")
    async def children_take_back(child_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        return await run_change(session, request, "take volume back", lambda s, who: children.take_back(s, who, valid_id(child_id)))

    @app.post(ONE + "/end")
    async def children_end(child_id: int, body: EndBody, request: Request, session: AsyncSession = Depends(get_db)):
        return await run_change(session, request, "change end", lambda s, who: children.change_end(s, who, valid_id(child_id), body.days))


def _register_access(app: FastAPI, get_db) -> None:
    @app.post(ONE + "/groups")
    async def children_groups(child_id: int, body: GroupsBody, request: Request, session: AsyncSession = Depends(get_db)):
        return await run_change(
            session, request, "change groups", lambda s, who: children.change_groups(s, who, valid_id(child_id), body.groups)
        )

    @app.post(ONE + "/permissions")
    async def children_permissions(
        child_id: int, body: PermissionsBody, request: Request, session: AsyncSession = Depends(get_db)
    ):
        return await run_change(session, request, "change permissions", lambda s, who: children.change_permissions(
            s, who, valid_id(child_id), body.permissions,
        ))

    @app.post(ONE + "/login")
    async def children_login(child_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        return await run_change(session, request, "new login", lambda s, who: children.new_login(s, who, valid_id(child_id)))

    @app.post(ONE + "/link")
    async def children_link(child_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        return await run_change(session, request, "telegram link", lambda s, who: children.owner_link(s, who, valid_id(child_id)))

    @app.post(ONE + "/switch")
    async def children_switch(child_id: int, body: SwitchBody, request: Request, session: AsyncSession = Depends(get_db)):
        return await run_change(
            session, request, "switch sub-representative", lambda s, who: children.switch(s, who, valid_id(child_id), on=body.on)
        )

    @app.post(ONE + "/delete")
    async def children_delete(child_id: int, body: ReasonBody, request: Request, session: AsyncSession = Depends(get_db)):
        return await run_change(
            session, request, "delete sub-representative",
            lambda s, who: children.remove(s, who, valid_id(child_id), reason=body.reason.strip()),
        )
