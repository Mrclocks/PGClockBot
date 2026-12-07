"""Web panel: one plan category's own wholesale terms, saved from the «فروش عمده» pane of the plan modal.

Every route resolves the category through the staff's own shop (``get_owned_category``), so a
category id in the address never reaches another shop's category. A category's custom plan is
edited in ``custom_plan_pages``.
"""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PlanCategory
from app.services.category_sales_admin import parse_category_wholesale_form, save_category_wholesale
from app.services.plan_categories import AUDIENCE_USERS, get_owned_category, normalize_audience

CATEGORY_NOT_FOUND = "دستهٔ پلن کاربران یافت نشد"


def _plans_url(*, ok: str = "", err: str = "") -> str:
    return "/plans" + (f"?ok={quote(ok)}" if ok else (f"?err={quote(err)}" if err else ""))


async def _users_category(session: AsyncSession, category_id: int, staff: dict) -> PlanCategory | None:
    category = await get_owned_category(session, category_id, staff)
    if category is None or normalize_audience(category.audience) != AUDIENCE_USERS:
        return None
    return category


def register_category_sales_pages(
    app: FastAPI,
    *,
    require_perm: Callable[[str], Callable[..., object]],
    get_db: Callable[..., object],
) -> None:
    @app.get("/plans/categories/{category_id}/sales")
    async def category_sales_page(category_id: int, staff: dict = Depends(require_perm("plans"))):
        """The former page of a category's terms; its links now land on the plans list."""
        return RedirectResponse("/plans", status_code=303)

    @app.post("/plans/categories/{category_id}/wholesale")
    async def category_wholesale_save(
        category_id: int,
        request: Request,
        staff: dict = Depends(require_perm("plans")),
        session: AsyncSession = Depends(get_db),
    ):
        category = await _users_category(session, category_id, staff)
        if category is None:
            return RedirectResponse(_plans_url(err=CATEGORY_NOT_FOUND), status_code=303)
        try:
            data = parse_category_wholesale_form(await request.form())
        except ValueError as exc:
            return RedirectResponse(_plans_url(err=str(exc)), status_code=303)
        await save_category_wholesale(session, category, data)
        return RedirectResponse(_plans_url(ok=f"فروش عمدهٔ دستهٔ «{category.name}» ذخیره شد"), status_code=303)
