"""Web pages for the packages a representative makes for its sub-representatives (``/resellers/child-plans``)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Path, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChildPackage
from app.services import child_packages as packages
from app.services.authz import authz_from_staff, can_shop
from app.services.button_styles import CATEGORY_BUTTON_STYLE_OPTIONS
from app.services.child_sales import sales_state
from app.services.db_safe import rollback_quiet
from app.services.numbers import parse_bounded_int, to_fa_digits
from app.services.panel_nav import CHILD_PLANS_HREF
from app.services.plan_categories import AUDIENCE_CHILDREN, list_categories
from app.services.plan_category_board import build_plan_board, category_tones
from app.services.representative_group_roles import PICK_ONE
from app.services.representative_shares import ShareError
from app.services.table_bulk import parse_bulk_ids
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)

LIST_URL = CHILD_PLANS_HREF
ONE_URL = LIST_URL + "/{package_id}"
ID_MAX = 2**31 - 1
NUMBER_MAX = 10**10
BAD_NUMBER = "حجم، تعداد کاربر، مدت و قیمت باید عدد صحیح باشند"
FAILED = "انجام نشد؛ چند لحظه بعد دوباره تلاش کنید"
SAVED, REMOVED = "پلن ذخیره شد", "پلن «{name}» حذف شد"
TURNED_ON, TURNED_OFF = "پلن روشن شد", "پلن خاموش شد؛ زیرمجموعه‌هایی که آن را دارند تمدیدش می‌کنند"
FORBIDDEN = "forbidden"
NOTHING_CHOSEN = "هیچ پلنی انتخاب نشده"


BULK_WORDS: dict[packages.BulkWork, tuple[str, str]] = {
    "toggle": ("وضعیت {n} پلن تغییر کرد", "هیچ پلنی تغییر نکرد"),
    "delete": ("{n} پلن حذف شد", "هیچ پلنی حذف نشد"),
}


def _bulk_sentence(work: packages.BulkWork, result: packages.BulkResult) -> str:
    done, none = BULK_WORDS[work]
    why = "؛ ".join(dict.fromkeys(result.refusals))
    if not result.done:
        raise ShareError(why or none)
    changed = done.format(n=to_fa_digits(result.done))
    return f"{changed} · {to_fa_digits(len(result.refusals))} پلن نه: {why}" if why else changed


def _back(*, ok: str = "", err: str = "") -> RedirectResponse:
    return RedirectResponse(f"{LIST_URL}?{'err' if err else 'ok'}={quote(err or ok, safe='')}", status_code=303)


def _number(form: Mapping[str, Any], name: str) -> int:
    raw = str(form.get(name) or "").strip()
    if not raw:
        return 0
    try:
        return parse_bounded_int(raw, 0, NUMBER_MAX)
    except ValueError:
        raise ShareError(BAD_NUMBER) from None


def _values(form: Any) -> packages.PackageValues:
    """A list the form did not show stays as it is; for a new package that is all groups and the usual permissions."""
    groups = tuple(_number({"group": raw}, "group") for raw in form.getlist("group"))
    if form.get("groups_shown") and not groups:
        raise ShareError(PICK_ONE)
    keys = tuple(name.removeprefix("perm_") for name in form if name.startswith("perm_"))
    return packages.PackageValues(
        name=str(form.get("name") or ""), description=str(form.get("description") or ""),
        gb=_number(form, "gb"), users=_number(form, "users"), duration_days=_number(form, "duration_days"),
        price=_number(form, "price"), category_id=str(form.get("category_id") or ""),
        sort_order=_number(form, "sort_order") if "sort_order" in form else None,
        group_ids=groups if form.get("groups_shown") else None,
        permissions=keys if form.get("permissions_shown") else None,
    )


async def _done(session: AsyncSession, work: Any, *, what: str) -> Response:
    """Run one change; the work returns the sentence for the list page."""
    try:
        return _back(ok=await work)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=FORBIDDEN) from exc
    except ShareError as exc:
        await rollback_quiet(session)
        return _back(err=str(exc))
    except Exception:
        logger.exception("sub-representative package %s failed", what)
        await rollback_quiet(session)
        return _back(err=FAILED)


async def _form(
    request: Request, session: AsyncSession, staff: dict[str, Any], *, render: Callable, package: ChildPackage | None = None
) -> Response:
    groups_error, choices = "", None
    category_id = package.category_id if package is not None else request.query_params.get("category")
    try:
        choices = await packages.choices_for(session, staff, package)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=FORBIDDEN) from exc
    except ShareError as exc:
        # Without the groups a save would give every group to a package that is limited to some.
        groups_error = str(exc)
    categories = await list_categories(session, staff, audience=AUDIENCE_CHILDREN)
    ui = await get_all_settings(session, reseller_id=staff.get("bot_user_id"))
    return render(request, "_child_package_form.html", {
        "staff": staff, "package": package, "choices": choices, "groups_error": groups_error,
        "categories": categories, "category_id": category_id,
        "tones": category_tones(categories, ui, audience=AUDIENCE_CHILDREN),
        "category_style_options": CATEGORY_BUTTON_STYLE_OPTIONS, "can_sort": can_shop(authz_from_staff(staff), "plans"),
    })


def register_child_package_pages(app: FastAPI, *, render: Callable, require_staff: Callable, get_db: Callable) -> None:
    _register_views(app, render=render, require_staff=require_staff, get_db=get_db)
    _register_changes(app, require_staff=require_staff, get_db=get_db)


def _register_views(app: FastAPI, *, render: Callable, require_staff: Callable, get_db: Callable) -> None:
    @app.get(LIST_URL, response_class=HTMLResponse)
    async def child_packages(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db)
    ) -> Response:
        try:
            listing = await packages.package_list(session, staff)
            sales = await sales_state(session, staff, reads_panel=False)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=FORBIDDEN) from exc
        categories = await list_categories(session, staff, audience=AUDIENCE_CHILDREN)
        ui = await get_all_settings(session, reseller_id=staff.get("bot_user_id"))
        return render(request, "child_packages.html", {
            "staff": staff, "packages": listing.packages, "holders": listing.holders, "sales": sales,
            "board": build_plan_board(listing.packages, categories, ui=ui, audience=AUDIENCE_CHILDREN),
            "category_style_options": CATEGORY_BUTTON_STYLE_OPTIONS, "can_sort": can_shop(authz_from_staff(staff), "plans"),
            "flash_ok": request.query_params.get("ok"), "flash_err": request.query_params.get("err"),
        })

    @app.get(LIST_URL + "/new", response_class=HTMLResponse)
    async def new_child_package(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db)
    ) -> Response:
        return await _form(request, session, staff, render=render)

    @app.get(ONE_URL, response_class=HTMLResponse)
    async def one_child_package(
        request: Request, package_id: int = Path(gt=0, le=ID_MAX), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        try:
            package = await packages.own_package(session, staff, package_id)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=FORBIDDEN) from exc
        except ShareError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return await _form(request, session, staff, render=render, package=package)


def _register_changes(app: FastAPI, *, require_staff: Callable, get_db: Callable) -> None:
    async def save(request: Request, session: AsyncSession, staff: dict[str, Any], package_id: int | None) -> str:
        await packages.save_package(session, staff, _values(await request.form()), package_id=package_id)
        return SAVED

    @app.post(LIST_URL)
    async def create_child_package(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db)
    ) -> Response:
        return await _done(session, save(request, session, staff, None), what="creation")

    @app.post(LIST_URL + "/bulk-action")
    async def change_child_packages(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db)
    ) -> Response:
        async def change() -> str:
            form = await request.form()
            ids, work = parse_bulk_ids(form.getlist("ids")), form.get("action")
            if work not in BULK_WORDS or not ids:
                raise ShareError(NOTHING_CHOSEN)
            return _bulk_sentence(work, await packages.change_many(session, staff, ids, work))

        return await _done(session, change(), what="bulk change")

    @app.post(ONE_URL)
    async def save_child_package(
        request: Request, package_id: int = Path(gt=0, le=ID_MAX), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        return await _done(session, save(request, session, staff, package_id), what="change")

    @app.post(ONE_URL + "/toggle")
    async def toggle_child_package(
        package_id: int = Path(gt=0, le=ID_MAX), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        async def toggle() -> str:
            is_on = (await packages.own_package(session, staff, package_id)).is_active
            await packages.switch_package(session, staff, package_id, on=not is_on)
            return TURNED_OFF if is_on else TURNED_ON

        return await _done(session, toggle(), what="switch")

    @app.post(ONE_URL + "/delete")
    async def delete_child_package(
        package_id: int = Path(gt=0, le=ID_MAX), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        async def delete() -> str:
            return REMOVED.format(name=await packages.delete_package(session, staff, package_id))

        return await _done(session, delete(), what="removal")
