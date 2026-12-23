"""Support settings › «پاسخ‌های آماده» and «دسته‌های تیکت»: add and delete a desk's canned replies and categories."""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.authz import authz_from_staff, can_shop
from app.services.shop_scope import is_platform_admin, runs_a_shop, shop_owner_id
from app.services.ticket_canned import add_canned, delete_canned
from app.services.ticket_categories import CategoryError, add_category, delete_category

PAGE = "/tickets?supports=1&stab=canned"
CATEGORIES_PAGE = "/tickets?supports=1&stab=categories"


def canned_desk(staff: dict) -> int | None:
    """The desk whose replies the caller manages (None = platform); raises ``PermissionError``.

    The same people who edit the desk's support texts: the Owner, or a shop operator with ``shop_settings``.
    """
    if is_platform_admin(staff):
        return None
    if not runs_a_shop(staff) or not can_shop(authz_from_staff(staff), "shop_settings"):
        raise PermissionError("دسترسی ندارید")
    shop_id = shop_owner_id(staff)
    if not shop_id:
        raise PermissionError("محدودهٔ فروشگاه مشخص نیست")
    return int(shop_id)


def register_ticket_canned_pages(app: FastAPI, *, require_staff: Callable, get_db: Callable) -> None:
    @app.post("/tickets/canned/add")
    async def canned_add(staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db),
                         title: str = Form(""), body: str = Form("")):
        try:
            await add_canned(session, canned_desk(staff), title=title, body=body)
        except PermissionError:
            return RedirectResponse("/home", status_code=303)
        except ValueError as exc:
            return RedirectResponse(f"{PAGE}&err={quote(str(exc))}", status_code=303)
        return RedirectResponse(f"{PAGE}&saved=1", status_code=303)

    @app.post("/tickets/canned/{reply_id}/delete")
    async def canned_delete(reply_id: int, staff: dict = Depends(require_staff),
                            session: AsyncSession = Depends(get_db)):
        try:
            await delete_canned(session, canned_desk(staff), reply_id)
        except PermissionError:
            return RedirectResponse("/home", status_code=303)
        return RedirectResponse(f"{PAGE}&saved=1", status_code=303)

    @app.post("/tickets/categories/add")
    async def category_add(staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db),
                           title: str = Form("")):
        try:
            await add_category(session, canned_desk(staff), title)
        except PermissionError:
            return RedirectResponse("/home", status_code=303)
        except CategoryError as exc:
            return RedirectResponse(f"{CATEGORIES_PAGE}&err={quote(str(exc))}", status_code=303)
        return RedirectResponse(f"{CATEGORIES_PAGE}&saved=1", status_code=303)

    @app.post("/tickets/categories/{category_id}/delete")
    async def category_delete(category_id: int, staff: dict = Depends(require_staff),
                              session: AsyncSession = Depends(get_db)):
        try:
            await delete_category(session, canned_desk(staff), category_id)
        except PermissionError:
            return RedirectResponse("/home", status_code=303)
        return RedirectResponse(f"{CATEGORIES_PAGE}&saved=1", status_code=303)
