"""Mini App routes of «پلن‌های زیرمجموعه»: a representative's own packages for its sub-representatives."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import Depends, FastAPI, Request
from pydantic import Field, StrictInt
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.miniapp_children import Body, GroupId, SwitchBody, run_change
from app.api.miniapp_pages import _no_store
from app.api.miniapp_staff_access import ID_MAX, staff_errors, staff_member, valid_id
from app.services import miniapp_child_packages as pages
from app.services.child_packages import MAX_ORDER, NAME_MAX, TEXT_MAX, PackageValues

NUMBER_MAX = 10**10
BASE = "/api/mini/staff/child-plans"
ONE = BASE + "/{package_id}"


class PackageBody(Body):
    name: str = Field(min_length=1, max_length=NAME_MAX)
    description: str = Field("", max_length=TEXT_MAX)
    gb: StrictInt = Field(ge=1, le=NUMBER_MAX)
    users: StrictInt = Field(0, ge=0, le=NUMBER_MAX)
    days: StrictInt = Field(0, ge=0, le=NUMBER_MAX)
    price: StrictInt = Field(0, ge=0, le=NUMBER_MAX)
    category: StrictInt = Field(0, ge=0, le=ID_MAX)
    # Left out by a page opened before it could be set.
    sort: StrictInt | None = Field(None, ge=0, le=MAX_ORDER)
    # Left out when the window could not show them: they stay as they are.
    groups: list[GroupId] | None = Field(None, min_length=1, max_length=200)
    permissions: list[str] | None = Field(None, max_length=100)

    def values(self) -> PackageValues:
        return PackageValues(
            name=self.name, description=self.description, gb=self.gb, users=self.users, duration_days=self.days,
            price=self.price, category_id=self.category or None, sort_order=self.sort,
            group_ids=None if self.groups is None else tuple(self.groups),
            permissions=None if self.permissions is None else tuple(self.permissions),
        )


def register_miniapp_child_packages(app: FastAPI, *, get_db: Callable) -> None:
    _register_reading(app, get_db)
    _register_changes(app, get_db)


def _register_reading(app: FastAPI, get_db: Callable) -> None:
    @app.get(BASE)
    async def child_plans(request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "sub-representative packages"):
            return _no_store(await pages.packages_page(session, who))

    @app.get(BASE + "/new")
    async def child_plan_new(request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "new sub-representative package"):
            return _no_store(await pages.package_form(session, who))

    @app.get(ONE)
    async def child_plan_form(package_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request)
        async with staff_errors(session, "sub-representative package"):
            return _no_store(await pages.package_form(session, who, valid_id(package_id)))


def _register_changes(app: FastAPI, get_db: Callable) -> None:
    @app.post(BASE)
    async def child_plan_create(body: PackageBody, request: Request, session: AsyncSession = Depends(get_db)):
        return await run_change(session, request, "create package", lambda s, who: pages.save_package(s, who, body.values()))

    @app.post(ONE)
    async def child_plan_save(package_id: int, body: PackageBody, request: Request, session: AsyncSession = Depends(get_db)):
        return await run_change(session, request, "change package", lambda s, who: pages.save_package(
            s, who, body.values(), package_id=valid_id(package_id),
        ))

    @app.post(ONE + "/switch")
    async def child_plan_switch(package_id: int, body: SwitchBody, request: Request, session: AsyncSession = Depends(get_db)):
        return await run_change(session, request, "switch package", lambda s, who: pages.switch_package(
            s, who, valid_id(package_id), on=body.on,
        ))

    @app.post(ONE + "/delete")
    async def child_plan_delete(package_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        return await run_change(
            session, request, "delete package", lambda s, who: pages.delete_package(s, who, valid_id(package_id))
        )
