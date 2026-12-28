"""«وصل به مشتری»: hand a subscription made straight on the panel to a customer of the bot (loaded when opened)."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import pg_page_common
from app.api.pg_route_support import PANEL_FAILURES, back_to, fragment_error, panel_error_text
from app.services.action_reasons import ReasonRequired, reason_from_form
from app.services.pg_user_sort import PG_USERS_PATH
from app.services.service_import_assign import NO_PERMISSION, may_assign_existing_services
from app.services.shop_scope import ShopScopeError
from app.services.subscription_customers import link_to_customer

OUT_OF_REACH = "این اشتراک در دسترس شما نیست"
CUSTOMER_PATH = PG_USERS_PATH + "/{user_id}/customer"


def register_pg_user_customer_pages(
    app: FastAPI, *, render: Callable, require_pg_perm: Callable, get_db: Callable
) -> None:
    require_users_page = require_pg_perm("pg_users")

    @app.get(CUSTOMER_PATH, response_class=HTMLResponse)
    async def pg_user_customer_form(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_users_page),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        if not may_assign_existing_services(staff):
            return fragment_error(NO_PERMISSION)
        try:
            record = await pg_page_common._assert_owned_user(staff, user_id, session=session)
        except PANEL_FAILURES as exc:
            return fragment_error(panel_error_text(exc))
        if record is None:
            return fragment_error(OUT_OF_REACH)
        return render(
            request, "_pg_user_customer_body.html", {"user_id": user_id, "username": str(record.get("username") or "")}
        )

    @app.post(CUSTOMER_PATH)
    async def pg_user_customer_save(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_users_page),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        if not may_assign_existing_services(staff):
            return back_to(PG_USERS_PATH, err=NO_PERMISSION)
        form = await request.form()
        try:
            reason = reason_from_form(form)
            record = await pg_page_common._assert_owned_user(staff, user_id, session=session)
            if record is None:
                return back_to(PG_USERS_PATH, err=OUT_OF_REACH)
            user, linked = await link_to_customer(
                session, staff, {**record, "id": user_id}, customer=str(form.get("customer") or ""), reason=reason,
                notify_customer=form.get("notify") == "1",
            )
        except (PermissionError, ReasonRequired) as exc:
            return back_to(PG_USERS_PATH, err=str(exc))
        except ShopScopeError as exc:
            return back_to(PG_USERS_PATH, err=exc.message)
        except PANEL_FAILURES as exc:
            return back_to(PG_USERS_PATH, err=panel_error_text(exc))
        name = user.full_name or user.username or user.telegram_id
        return back_to(PG_USERS_PATH, ok=f"اشتراک {linked.panel_username} به «{name}» وصل شد")
