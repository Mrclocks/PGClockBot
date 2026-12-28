"""«تمدید»: the short renewal window of one subscription (loaded when opened)."""

from __future__ import annotations

import logging
from collections.abc import Callable

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import pg_page_common
from app.api.pg_route_support import PANEL_FAILURES, back_to, fragment_error, panel_error_text
from app.services.customer_action_notices import pg_user_targets
from app.services.db_safe import rollback_quiet
from app.services.formatting import pg_expire_fields
from app.services.payg_gate import shop_rate_summary
from app.services.pg_access import staff_user_actions
from app.services.pg_user_edit import renewal_refusal
from app.services.pg_user_quick_renewal import DAY_CHOICES, renew_quickly, renewal_plans, seen_end
from app.services.pg_user_sort import PG_USERS_PATH
from app.services.pg_user_write import EDIT_DENIED
from app.services.provision_gate import reseller_id_from_staff
from app.services.shop_manual_adjust import new_request_key
from app.services.shop_scope import ShopScopeError
from app.services.staff_action_claims import UnknownOutcome

logger = logging.getLogger(__name__)

OUT_OF_REACH = "این اشتراک در دسترس شما نیست"
ALREADY_DONE = "این تمدید قبلاً انجام شده بود"
RENEW_PATH = PG_USERS_PATH + "/{user_id}/renew"


def register_pg_user_renew_pages(app: FastAPI, *, render: Callable, require_pg_perm: Callable, get_db: Callable) -> None:
    require_users_page = require_pg_perm("pg_users")

    @app.get(RENEW_PATH, response_class=HTMLResponse)
    async def pg_user_renew_form(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_users_page),
        session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        may = staff_user_actions(staff)
        if not may["update"]:
            return fragment_error(EDIT_DENIED)
        try:
            record = await pg_page_common._assert_owned_user(staff, user_id, session=session)
            if record is None:
                return fragment_error(OUT_OF_REACH)
            if refusal := renewal_refusal(record):
                return fragment_error(refusal, status_code=200)
            has_customer = bool(await pg_user_targets(session, staff, pg_user_id=user_id))
        except ShopScopeError as exc:
            return fragment_error(exc.message)
        except PANEL_FAILURES as exc:
            return fragment_error(panel_error_text(exc))
        context = {
            "user_id": user_id, "record": record, "days_left": pg_expire_fields(record)["days_left"],
            "seen_end": seen_end(record), "request_key": new_request_key(), "day_choices": DAY_CHOICES,
            "plans": await renewal_plans(session, staff), "resets_usage": may["reset_usage"], "has_customer": has_customer,
            "payg_rates": await shop_rate_summary(session, reseller_id_from_staff(staff)),
        }
        return render(request, "_pg_user_renew_body.html", context)

    @app.post(RENEW_PATH)
    async def pg_user_renew(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_users_page),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        if not staff_user_actions(staff)["update"]:
            return back_to(PG_USERS_PATH, err=EDIT_DENIED)
        form = await request.form()
        try:
            record = await pg_page_common._assert_owned_user(staff, user_id, session=session)
            if record is None:
                return back_to(PG_USERS_PATH, err=OUT_OF_REACH)
            client = await pg_page_common.staff_pg_client(session, staff)
            renewed = await renew_quickly(session, client, staff, {**record, "id": user_id}, form)
        except (UnknownOutcome, ShopScopeError) as exc:
            return back_to(PG_USERS_PATH, err=str(exc))
        except PANEL_FAILURES as exc:
            await rollback_quiet(session)
            logger.warning("quick renewal failed user_id=%s", user_id, exc_info=True)
            return back_to(PG_USERS_PATH, err=panel_error_text(exc))
        if renewed is None:
            return back_to(PG_USERS_PATH, ok=ALREADY_DONE)
        if renewed.error:
            return back_to(PG_USERS_PATH, err=f"{renewed.message}، ولی مصرف صفر نشد: {renewed.error}")
        return back_to(PG_USERS_PATH, ok=renewed.message)
