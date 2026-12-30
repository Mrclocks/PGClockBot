"""The panel page where staff move one customer's service to another plan."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, UserService
from app.services.action_reasons import reason_from_form
from app.services.authz import authz_from_staff
from app.services.bot_user_admin import CUSTOMER_SERVICES_PERMISSION, get_owned_service
from app.services.db_safe import rollback_quiet
from app.services.no_other_plan import fix_path
from app.services.numbers import parse_int
from app.services.platform_identity import is_explicit_owner_staff
from app.services.redact import user_safe_error
from app.services.shop_manual_adjust import new_request_key
from app.services.shop_membership import assert_customer_in_staff_scope
from app.services.shop_scope import ShopScopeError, resolve_shop_scope_id
from app.services.staff_action_claims import UnknownOutcome
from app.services.staff_plan_change import STAFF_WAYS, PlanChoice, change_customer_plan, staff_change_view

logger = logging.getLogger(__name__)

PATH = "/users/{user_id}/services/{service_id}/plan"
NOT_FOUND = "سرویس یافت نشد"
BAD_FORM = "فرم ناقص است؛ صفحه را دوباره باز کنید"
FAILED = "تغییر پلن انجام نشد؛ اتصال پاسارگارد را بررسی و دوباره تلاش کنید"
MAX_INT = 2**31 - 1


def _to(path: str, *, ok: str = "", err: str = "") -> RedirectResponse:
    mark = "&" if "?" in path else "?"
    return RedirectResponse(f"{path}{mark}{'err' if err else 'ok'}={quote(err or ok)}", status_code=303)


async def _load(session: AsyncSession, staff: dict[str, Any], user_id: int, service_id: int) -> tuple[BotUser, UserService]:
    """The customer and the service, both inside the shop of this staff member."""
    if not (0 < user_id <= MAX_INT and 0 < service_id <= MAX_INT):
        raise ValueError(NOT_FOUND)
    user = await session.get(BotUser, user_id)
    if user is None:
        raise ValueError(NOT_FOUND)
    await assert_customer_in_staff_scope(session, staff, user)
    service = await get_owned_service(
        session, bot_user_id=user_id, service_id=service_id, shop_id=resolve_shop_scope_id(staff)
    )
    return user, service


def _choice_from_form(form: Mapping[str, Any]) -> PlanChoice:
    way = str(form.get("way") or "")
    if way not in STAFF_WAYS:
        raise ValueError(BAD_FORM)
    try:
        plan_id, amount = (parse_int(str(form.get(name) or "")) for name in ("plan_id", f"amount_{way}"))
    except ValueError:
        raise ValueError(BAD_FORM) from None
    if not (0 < plan_id <= MAX_INT and 0 <= amount <= MAX_INT):
        raise ValueError(BAD_FORM)
    return PlanChoice(plan_id, way, str(form.get("payment") or ""), amount, str(form.get("request_key") or ""))


def _refusal(exc: Exception) -> str:
    return exc.message if isinstance(exc, ShopScopeError) else user_safe_error(exc, fallback=FAILED)


def register_customer_plan_pages(app: FastAPI, *, render: Callable, require_perm: Callable, get_db: Callable) -> None:
    require_services = require_perm(CUSTOMER_SERVICES_PERMISSION)

    @app.get(PATH, response_class=HTMLResponse)
    async def customer_plan_page(
        user_id: int, service_id: int, request: Request, staff: dict = Depends(require_services),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        try:
            user, service = await _load(session, staff, user_id, service_id)
        except (ValueError, ShopScopeError) as exc:
            return _to("/users", err=_refusal(exc))
        shop_id = resolve_shop_scope_id(staff)
        try:
            view = await staff_change_view(session, staff, customer=user, service=service, shop_id=shop_id)
        except (ValueError, PermissionError) as exc:
            return _to(f"/users?edit={user_id}", err=_refusal(exc))
        fix_href = fix_path(
            view.nothing, authz_from_staff(staff), shop_id=shop_id, is_owner=is_explicit_owner_staff(staff)
        ) if view.nothing else ""
        return render(request, "customer_plan.html", {
            "fix_href": fix_href,
            "staff": staff, "user": user, "service": service, "view": view, "request_key": new_request_key(),
            "flash_ok": request.query_params.get("ok"), "flash_err": request.query_params.get("err"),
        })

    @app.post(PATH)
    async def customer_plan_save(
        user_id: int, service_id: int, request: Request, staff: dict = Depends(require_services),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        page = PATH.format(user_id=int(user_id), service_id=int(service_id))
        try:
            user, service = await _load(session, staff, user_id, service_id)
        except (ValueError, ShopScopeError) as exc:
            return _to("/users", err=_refusal(exc))
        form = await request.form()
        try:
            done = await change_customer_plan(
                session, staff, customer=user, service=service, shop_id=resolve_shop_scope_id(staff),
                choice=_choice_from_form(form), reason=reason_from_form(form),
            )
        except (ValueError, PermissionError, UnknownOutcome) as exc:
            await rollback_quiet(session)
            return _to(page, err=_refusal(exc))
        except Exception:  # noqa: BLE001 - the detail stays in the log, staff see a safe text
            logger.exception("staff plan change failed service=%s", service_id)
            await rollback_quiet(session)
            return _to(page, err=FAILED)
        return _to(f"/users?edit={int(user_id)}", ok=done)
