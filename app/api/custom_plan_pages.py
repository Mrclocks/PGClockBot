"""Web panel: the shop's custom plans (پلن دلخواه), one per place (main menu or a users category).

Created from «افزودن پلن ← دلخواه», edited on their own page like a fixed plan, and listed inside
their category on the plans page. Every route resolves the shop from the signed-in staff, and the
service re-checks every category against that shop.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.button_styles import PLAN_BUTTON_STYLE_OPTIONS, parse_custom_plan_button_style_form
from app.services.category_sales import CUSTOM_POSITIONS
from app.services.custom_plan_places import (
    NOT_FOUND,
    CustomPlanInput,
    custom_plan_board,
    parse_custom_plan_form,
    parse_place,
    remove_custom_plan,
    save_custom_plan,
)
from app.services.numbers import to_fa_digits
from app.services.orders import parse_naming_form
from app.services.pg_quota import PgQuotaError, assert_custom_plan_range_within_limits
from app.services.plan_categories import list_categories
from app.services.plan_category_board import category_tones
from app.services.plans_catalog import (
    catalog_owner_id,
    load_pg_plan_options,
    parse_group_ids_from_form,
    plan_groups_denial,
    plan_template_denial,
    require_catalog_owner_id,
    role_requires_template,
)
from app.services.shop_scope import ShopScopeError, is_platform_admin
from app.services.users import get_all_settings

PLANS_URL = "/plans"


def _redirect(url: str, *, ok: str = "", err: str = "") -> RedirectResponse:
    query = f"?ok={quote(ok)}" if ok else (f"?err={quote(err)}" if err else "")
    return RedirectResponse(f"{url}{query}", status_code=303)


def _edit_url(place: str) -> str:
    return f"/plans/custom/{place}/edit"


def _shop_settings(form: Mapping[str, object]) -> dict[str, str]:
    """Shop-wide display settings every custom plan shares: its bot button colour and service names."""
    prefix, suffix, pattern = parse_naming_form(
        form,
        prefix_key="custom_plan_username_prefix",
        suffix_key="custom_plan_username_suffix",
        pattern_key="custom_plan_username_pattern",
    )
    values = {
        "custom_plan_username_prefix": prefix or "",
        "custom_plan_username_suffix": suffix or "",
        "custom_plan_username_pattern": pattern or "",
    }
    if "custom_plan_button_style" in form:
        style = parse_custom_plan_button_style_form(form)
        values["custom_plan_button_style"] = "" if style is None else style
    return values


async def _validated(request: Request, staff: dict, session: AsyncSession) -> tuple[CustomPlanInput, dict]:
    """The posted plan and display settings; ValueError or PgQuotaError with a safe message."""
    form = await request.form()
    data = parse_custom_plan_form(
        form, group_ids=parse_group_ids_from_form(form), template_only=role_requires_template(staff)
    )
    denial = (
        plan_template_denial(staff, data.template_id)
        if data.template_id
        else plan_groups_denial(staff, data.group_ids)
    )
    if denial:
        raise ValueError(denial)
    terms = data.terms
    await assert_custom_plan_range_within_limits(
        staff,
        min_gb=terms.min_gb,
        max_gb=terms.max_gb,
        min_days=terms.min_days,
        max_days=terms.max_days,
        session=session,
    )
    return data, _shop_settings(form)


def _saved_message(*, moved: bool, moved_services: int) -> str:
    if not moved:
        return "پلن دلخواه ذخیره شد"
    if moved_services:
        return f"پلن دلخواه جابه‌جا شد و {to_fa_digits(moved_services)} سفارش دلخواه قبلی هم همراهش رفت"
    return "پلن دلخواه جابه‌جا شد"


async def _save(
    request: Request, staff: dict, session: AsyncSession, *, source: int | None | str, error_url: str
) -> RedirectResponse:
    try:
        owner_id = require_catalog_owner_id(staff)
        data, extra = await _validated(request, staff, session)
        ui = await get_all_settings(session, reseller_id=owner_id)
        result = await save_custom_plan(session, ui, data, shop_id=owner_id, source=source, extra_settings=extra)
    except ShopScopeError as exc:
        return _redirect(PLANS_URL, err=exc.message)
    except PgQuotaError as exc:
        return _redirect(error_url, err=getattr(exc, "message", str(exc)))
    except ValueError as exc:
        return _redirect(error_url, err=str(exc))
    return _redirect(PLANS_URL, ok=_saved_message(moved=result.moved, moved_services=result.moved_services))


def register_custom_plan_pages(
    app: FastAPI,
    *,
    render: Callable[..., HTMLResponse],
    require_perm: Callable[[str], Callable[..., object]],
    get_db: Callable[..., object],
) -> None:
    @app.post("/plans/custom")
    async def custom_plan_create(
        request: Request,
        staff: dict = Depends(require_perm("plans")),
        session: AsyncSession = Depends(get_db),
    ):
        return await _save(request, staff, session, source="new", error_url=PLANS_URL)

    @app.get("/plans/custom/{place}/edit", response_class=HTMLResponse)
    async def custom_plan_edit_page(
        place: str,
        request: Request,
        staff: dict = Depends(require_perm("plans")),
        session: AsyncSession = Depends(get_db),
    ):
        owner_id = catalog_owner_id(staff)
        if not is_platform_admin(staff) and not owner_id:
            return _redirect(PLANS_URL, err=NOT_FOUND)
        try:
            category_id = parse_place(place)
        except ValueError:
            return _redirect(PLANS_URL, err=NOT_FOUND)
        values = await get_all_settings(session, reseller_id=owner_id)
        categories = await list_categories(session, staff)
        board = await custom_plan_board(session, values, shop_id=owner_id, categories=categories)
        view = board.shop if category_id is None else board.by_category.get(category_id)
        if view is None or not view.enabled:
            return _redirect(PLANS_URL, err=NOT_FOUND)
        templates, groups, pg_error = await load_pg_plan_options(staff, session=session)
        return render(
            request,
            "custom_plan_edit.html",
            {
                "staff": staff,
                "view": view,
                "board": board,
                "values": values,
                "templates": templates,
                "groups": groups,
                "pg_error": pg_error,
                "pg_template_only": role_requires_template(staff),
                "position_labels": CUSTOM_POSITIONS,
                "plan_style_options": PLAN_BUTTON_STYLE_OPTIONS,
                "plan_category_tones": category_tones(categories, values),
                "flash_ok": request.query_params.get("ok"),
                "flash_err": request.query_params.get("err"),
            },
        )

    @app.post("/plans/custom/{place}/edit")
    async def custom_plan_edit_save(
        place: str,
        request: Request,
        staff: dict = Depends(require_perm("plans")),
        session: AsyncSession = Depends(get_db),
    ):
        try:
            source = parse_place(place)
        except ValueError:
            return _redirect(PLANS_URL, err=NOT_FOUND)
        return await _save(request, staff, session, source=source, error_url=_edit_url(place))

    @app.post("/plans/custom/{place}/remove")
    async def custom_plan_remove(
        place: str,
        staff: dict = Depends(require_perm("plans")),
        session: AsyncSession = Depends(get_db),
    ):
        try:
            owner_id = require_catalog_owner_id(staff)
            category_id = parse_place(place)
            ui = await get_all_settings(session, reseller_id=owner_id)
            await remove_custom_plan(session, ui, shop_id=owner_id, category_id=category_id)
        except ShopScopeError as exc:
            return _redirect(PLANS_URL, err=exc.message)
        except ValueError as exc:
            return _redirect(PLANS_URL, err=str(exc))
        return _redirect(PLANS_URL, ok="پلن دلخواه از فروش برداشته شد")
