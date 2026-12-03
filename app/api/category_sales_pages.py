"""Web panel: one plan category's custom plan, wholesale terms and older custom services.

Every route resolves the category through the staff's own shop (``get_owned_category``), so a
category id in the address never reaches another shop's category.
"""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PlanCategory
from app.services.category_sales import CUSTOM_POSITIONS, custom_terms, sales_row
from app.services.category_sales_admin import (
    LINK_GROUPS,
    LINK_TEMPLATE,
    MAX_TIER_ROWS,
    PART_CUSTOM,
    CategorySalesInput,
    adopt_legacy_custom_services,
    legacy_custom_service_count,
    parse_category_sales_form,
    save_category_sales,
)
from app.services.numbers import to_fa_digits
from app.services.orders import parse_wholesale_tiers, wholesale_bounds
from app.services.pg_quota import PgQuotaError, assert_custom_plan_range_within_limits
from app.services.plan_categories import AUDIENCE_USERS, get_owned_category, normalize_audience
from app.services.plans_catalog import (
    catalog_owner_id,
    load_pg_plan_options,
    parse_group_ids_from_form,
    plan_groups_denial,
    plan_template_denial,
    role_requires_template,
)
from app.services.users import get_all_settings

CATEGORY_NOT_FOUND = "دستهٔ پلن کاربران یافت نشد"


# A save from the «دلخواه» pane of the plan modal returns to the plans list; any other value is ignored.
BACK_TO_PLANS = "plans"


def _page_url(category_id: int, *, ok: str = "", err: str = "", back: str = "") -> str:
    query = f"?ok={quote(ok)}" if ok else (f"?err={quote(err)}" if err else "")
    if back == BACK_TO_PLANS:
        return f"/plans{query}"
    return f"/plans/categories/{int(category_id)}/sales{query}"


async def _users_category(session: AsyncSession, category_id: int, staff: dict) -> PlanCategory | None:
    category = await get_owned_category(session, category_id, staff)
    if category is None or normalize_audience(category.audience) != AUDIENCE_USERS:
        return None
    return category


def _staff_denial(staff: dict, data: CategorySalesInput) -> str | None:
    """Why the staff's PasarGuard role cannot deliver this link, or None."""
    if data.link_mode == LINK_TEMPLATE:
        return plan_template_denial(staff, data.template_id)
    if data.link_mode == LINK_GROUPS:
        return plan_groups_denial(staff, data.group_ids)
    return None


async def _assert_range_deliverable(session: AsyncSession, staff: dict, ui: dict, data: CategorySalesInput) -> None:
    """The range a customer may pick, with the shop's values where the category keeps them."""
    merged = dict(ui)
    for column in ("custom_min_gb", "custom_max_gb", "custom_min_days", "custom_max_days"):
        if data.numbers.get(column) is not None:
            merged[column.replace("custom_", "custom_plan_")] = str(data.numbers[column])
    terms = custom_terms(merged)
    await assert_custom_plan_range_within_limits(
        staff,
        min_gb=terms.min_gb,
        max_gb=terms.max_gb,
        min_days=terms.min_days,
        max_days=terms.max_days,
        label="پلن دلخواه دسته",
        session=session,
    )


def _tier_rows(raw: str | None) -> list[dict]:
    rows = parse_wholesale_tiers(raw)[:MAX_TIER_ROWS]
    return rows + [{}] * (MAX_TIER_ROWS - len(rows))


def register_category_sales_pages(
    app: FastAPI,
    *,
    render: Callable[..., HTMLResponse],
    require_perm: Callable[[str], Callable[..., object]],
    get_db: Callable[..., object],
) -> None:
    @app.get("/plans/categories/{category_id}/sales", response_class=HTMLResponse)
    async def category_sales_page(
        category_id: int,
        request: Request,
        staff: dict = Depends(require_perm("plans")),
        session: AsyncSession = Depends(get_db),
    ):
        category = await _users_category(session, category_id, staff)
        if category is None:
            return RedirectResponse(f"/plans?err={quote(CATEGORY_NOT_FOUND)}", status_code=303)
        owner_id = catalog_owner_id(staff)
        values = await get_all_settings(session, reseller_id=owner_id)
        row = await sales_row(session, category.id)
        templates, groups, pg_error = await load_pg_plan_options(staff, session=session)
        shop_min_qty, shop_max_qty = wholesale_bounds(values)
        ctx = {
            "category": category,
            "row": row,
            "values": values,
            "templates": templates,
            "groups": groups,
            "pg_error": pg_error,
            "pg_template_only": role_requires_template(staff),
            "position_labels": CUSTOM_POSITIONS,
            "tier_rows": _tier_rows(row.wholesale_tiers if row else values.get("wholesale_tiers")),
            "shop_custom": custom_terms(values),
            "shop_min_qty": to_fa_digits(shop_min_qty),
            "shop_max_qty": to_fa_digits(shop_max_qty),
            "legacy_count": await legacy_custom_service_count(session, owner_id=category.owner_reseller_id),
            "flash_ok": request.query_params.get("ok"),
            "flash_err": request.query_params.get("err"),
        }
        return render(request, "category_sales.html", ctx)

    @app.post("/plans/categories/{category_id}/sales")
    async def category_sales_save(
        category_id: int,
        request: Request,
        staff: dict = Depends(require_perm("plans")),
        session: AsyncSession = Depends(get_db),
    ):
        category = await _users_category(session, category_id, staff)
        if category is None:
            return RedirectResponse(f"/plans?err={quote(CATEGORY_NOT_FOUND)}", status_code=303)
        form = await request.form()
        back = str(form.get("back") or "")
        try:
            data = parse_category_sales_form(form, group_ids=parse_group_ids_from_form(form))
            denial = _staff_denial(staff, data)
            if denial:
                raise ValueError(denial)
            if data.custom_enabled:
                values = await get_all_settings(session, reseller_id=catalog_owner_id(staff))
                await _assert_range_deliverable(session, staff, values, data)
        except PgQuotaError as exc:
            message = getattr(exc, "message", str(exc))
            return RedirectResponse(_page_url(category.id, err=message, back=back), status_code=303)
        except ValueError as exc:
            return RedirectResponse(_page_url(category.id, err=str(exc), back=back), status_code=303)
        await save_category_sales(session, category, data)
        saved = f"پلن دلخواه دستهٔ «{category.name}» ذخیره شد" if data.part == PART_CUSTOM else "تنظیمات فروش دسته ذخیره شد"
        return RedirectResponse(_page_url(category.id, ok=saved, back=back), status_code=303)

    @app.post("/plans/categories/{category_id}/adopt-custom")
    async def category_adopt_custom(
        category_id: int,
        staff: dict = Depends(require_perm("plans")),
        session: AsyncSession = Depends(get_db),
    ):
        category = await _users_category(session, category_id, staff)
        if category is None:
            return RedirectResponse(f"/plans?err={quote(CATEGORY_NOT_FOUND)}", status_code=303)
        moved = await adopt_legacy_custom_services(session, category)
        message = f"{to_fa_digits(moved)} سفارش دلخواه قبلی به این دسته منتقل شد" if moved else "سرویس دلخواه قبلی بدون دسته‌ای نبود"
        return RedirectResponse(_page_url(category.id, ok=message), status_code=303)
