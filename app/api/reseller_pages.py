from __future__ import annotations

"""Reseller plans, applications, and staff management pages."""

import logging

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import true
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.reseller_edit_pages import register_reseller_edit_pages
from app.api.reseller_page_forms import _feature_perms_from_form, _q
from app.api.reseller_plan_pages import register_reseller_plan_pages
from app.api.pg_route_support import panel_error_text
from app.api.representative_list_page import owner_list_page
from app.api.shop_payg_price_pages import first_prices_from_form
from app.api.sub_representative_pages import children_page
from app.db.models import ResellerApplicationStatus, ResellerPlan
from app.services.new_shop_children import choice_from_form
from app.services.person_tags import tags_of
from app.services.platform_identity import is_explicit_owner_staff
from app.services.reseller_app_notices import decided_outcome, remove_review_cards
from app.services.reseller_application_notify import (
    credentials_delivery_note,
    tell_applicant_approved,
    rejection_note,
    tell_applicant_rejected,
)
from app.services.shop_payg_prices import plans_by_price
from app.services.resellers import (
    approve_application,
    format_credentials_message,
    get_application,
    get_reseller_panel_base_url,
    list_applications,
    provision_reseller,
    reject_application,
)
from app.services.telegram_target import find_target_user
from app.services.redact import user_safe_error
from app.services.volume_allocation import apply_create_form_oversell

logger = logging.getLogger(__name__)


def _require_rep_mgmt(staff: dict) -> None:
    """Server deny for Hybrid Owner / L1 without live PG ``admins.create``."""
    from fastapi import HTTPException

    from app.services.representative_unification import (
        RepresentativeUnifyError,
        assert_staff_can_manage_representatives,
    )

    try:
        assert_staff_can_manage_representatives(staff)
    except RepresentativeUnifyError:
        raise HTTPException(status_code=403, detail="forbidden") from None


def register_reseller_pages(app, *, render, require_admin, get_db, require_staff=None):
    staff_dep = require_staff or require_admin

    def _tabs(active: str) -> list[dict]:
        # Plans live under unified /plans — no duplicate «پلن‌ها» tab here.
        return [
            {"href": "/resellers", "label": "لیست", "id": "list"},
            {"href": "/resellers/applications", "label": "درخواست‌ها", "id": "apps"},
        ]

    @app.get("/resellers", response_class=HTMLResponse)
    async def resellers_page(
        request: Request,
        staff: dict = Depends(staff_dep),
        session: AsyncSession = Depends(get_db),
    ):
        from fastapi import HTTPException

        from app.services.platform_identity import is_explicit_owner_staff
        from app.services.representative_unification import (
            RepresentativeUnifyError,
            assert_live_parent_for_child,
        )

        try:
            await assert_live_parent_for_child(session, staff)
        except RepresentativeUnifyError:
            raise HTTPException(status_code=403, detail="forbidden") from None

        if not is_explicit_owner_staff(staff):
            return await children_page(request, session, staff, render=render)

        return await owner_list_page(request, session, staff, render=render)

    @app.post("/resellers")
    async def reseller_create(
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        _require_rep_mgmt(staff)
        form = await request.form()
        try:
            # A numeric id or @username of someone who started the main bot (any shop's customer may be promoted).
            user = await find_target_user(session, str(form.get("telegram_id") or ""), scope=true())
        except ValueError as exc:
            return RedirectResponse(f"/resellers?err={_q(str(exc))}", status_code=303)
        plan_raw = str(form.get("plan_id") or "").strip()
        if not plan_raw.isdigit():
            return RedirectResponse(
                f"/resellers?err={_q('انتخاب پلن نمایندگی الزامی است')}",
                status_code=303,
            )
        plan = await session.get(ResellerPlan, int(plan_raw))
        if not plan or not plan.is_active:
            return RedirectResponse(
                f"/resellers?err={_q('پلن نمایندگی نامعتبر یا غیرفعال است')}",
                status_code=303,
            )
        from app.services.pg_admin_subscription import is_current_capacity_plan

        if is_current_capacity_plan(plan):
            return RedirectResponse(
                f"/resellers?err={_q('پلن «ظرفیت فعلی» فقط برای اعطای نماینده به ادمین از قبل موجود است')}",
                status_code=303,
            )
        try:
            own_prices = first_prices_from_form(form, plan, staff)
        except ValueError as exc:
            return RedirectResponse(f"/resellers?err={_q(str(exc))}", status_code=303)
        perms = _feature_perms_from_form(form)
        share_pg = bool(form.get("share_pg_panel_url"))
        pg_role_raw = str(form.get("pg_role_id") or "").strip()
        pg_role_id = int(pg_role_raw) if pg_role_raw.isdigit() else None
        from app.services.color_tags import apply_color_tag

        # Whitelist-only; form omission / junk → green (مطمئن).
        apply_color_tag(user, str(form.get("color_tag") or ""))
        panel_url = await get_reseller_panel_base_url(session)
        try:
            creds = await provision_reseller(
                session,
                user=user,
                plan=plan,
                web_permissions=perms,
                bot_permissions=perms,
                share_pg_panel_url=share_pg,
                pg_role_id=pg_role_id,
                panel_base_url=panel_url,
                shop_username=str(form.get("shop_username") or ""),
                may_create_children=choice_from_form(form, staff),
                first_prices=own_prices,
            )
        except Exception as e:
            return RedirectResponse(f"/resellers?err={_q(panel_error_text(e))}", status_code=303)
        await apply_create_form_oversell(
            session, int(user.id), form_value=form.get("allow_volume_oversell"),
            actor_is_owner=is_explicit_owner_staff(staff),
        )

        try:
            from app.bot import create_bot

            bot = create_bot()
            try:
                await bot.send_message(
                    user.telegram_id,
                    format_credentials_message(creds),
                    parse_mode="HTML",
                )
            finally:
                await bot.session.close()
        except Exception:
            logger.debug("reseller_create: ignored failure", exc_info=True)
        return RedirectResponse(
            f"/resellers?ok={_q('نماینده فعال شد — اطلاعات ورود (پاسارگارد + وب‌پنل) ارسال شد')}",
            status_code=303,
        )

    register_reseller_edit_pages(app, staff_dep=staff_dep, render=render, require_admin=require_admin, get_db=get_db)

    register_reseller_plan_pages(app, render=render, require_admin=require_admin, get_db=get_db)

    # ---- applications ----
    @app.get("/resellers/applications", response_class=HTMLResponse)
    async def reseller_apps_page(
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        _require_rep_mgmt(staff)
        from app.services.resellers import release_stale_pending_payment_apps

        released = await release_stale_pending_payment_apps(session)
        if released:
            await session.commit()
        apps = await list_applications(session)
        return render(
            request,
            "reseller_applications.html",
            {
                "staff": staff,
                "apps": apps,
                "person_tags": await tags_of(session, staff, [application.user for application in apps]),
                "own_price_plans": plans_by_price(
                    [application.plan for application in apps if application.plan]
                ) if is_explicit_owner_staff(staff) else {},
                "tabs": _tabs("apps"),
                "tab": "apps",
                "flash_ok": request.query_params.get("ok"),
                "flash_err": request.query_params.get("err"),
            },
        )

    @app.post("/resellers/applications/{app_id}/approve")
    async def reseller_app_approve(
        app_id: int,
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        _require_rep_mgmt(staff)
        app = await get_application(session, app_id)
        if not app:
            return RedirectResponse(f"/resellers/applications?err={_q('یافت نشد')}", status_code=303)
        try:
            own_prices = first_prices_from_form(await request.form(), app.plan, staff)
            creds = await approve_application(
                session,
                app,
                reviewer_tg=0,
                panel_base_url=await get_reseller_panel_base_url(session),
                first_prices=own_prices,
            )
        except Exception as e:
            return RedirectResponse(
                f"/resellers/applications?err={_q(panel_error_text(e))}", status_code=303
            )
        delivered = await tell_applicant_approved(session, app.user_id, creds)
        await remove_review_cards(session, app_id, decided_outcome(ResellerApplicationStatus.APPROVED.value, app_id))
        return RedirectResponse(
            f"/resellers/applications?ok={_q('تأیید شد — ' + credentials_delivery_note(delivered))}",
            status_code=303,
        )

    @app.post("/resellers/applications/{app_id}/reject")
    async def reseller_app_reject(
        app_id: int,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        _require_rep_mgmt(staff)
        app = await get_application(session, app_id)
        if not app:
            return RedirectResponse(f"/resellers/applications?err={_q('یافت نشد')}", status_code=303)
        try:
            refunded = await reject_application(session, app, reviewer_tg=0)
        except Exception as e:
            logger.warning("rejecting reseller application %s failed", app_id, exc_info=True)
            return RedirectResponse(
                f"/resellers/applications?err={_q(user_safe_error(e))}", status_code=303
            )
        await tell_applicant_rejected(session, app.user_id, refunded=refunded)
        await remove_review_cards(session, app_id, decided_outcome(ResellerApplicationStatus.REJECTED.value, app_id))
        done = f"رد شد — {rejection_note(refunded)}" if refunded else "رد شد"
        return RedirectResponse(f"/resellers/applications?ok={_q(done)}", status_code=303)
