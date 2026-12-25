from __future__ import annotations

"""Reseller plans, applications, and staff management pages."""

import logging

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select, true
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.reseller_edit_pages import register_reseller_edit_pages
from app.api.reseller_page_forms import _feature_perms_from_form, _q
from app.api.reseller_plan_pages import register_reseller_plan_pages
from app.api.sub_representative_pages import children_page
from app.config import normalize_pg_base_url
from app.db.models import BotUser, ResellerPlan, ResellerProfile
from app.services.account_hold_actions import may_hold_shops, shop_hold_rows
from app.services.db_safe import rollback_quiet
from app.services.list_query import parse_record_id
from app.services.pasarguard import get_pg
from app.services.new_shop_children import choice_from_form
from app.services.person_tags import representative_tags, tags_of
from app.services.platform_identity import is_explicit_owner_staff
from app.services.reseller_application_notify import (
    credentials_delivery_note,
    tell_applicant_approved,
    rejection_note,
    tell_applicant_rejected,
)
from app.services.resellers import (
    FEATURE_PERMS,
    approve_application,
    count_waiting_applications,
    default_reseller_panel_base_url,
    format_credentials_message,
    get_application,
    get_reseller_panel_base_url,
    list_active_reseller_plans,
    list_applications,
    provision_reseller,
    reject_application,
    reseller_pg_panel_url,
)
from app.services.shop_identity import list_shop_identity_issues
from app.services.telegram_target import find_target_user
from app.services.representative_warnings import risky_roles, uncapped_children
from app.services.representative_desk import sub_representative_links
from app.services.volume_allocation import apply_create_form_oversell, list_oversold_shop_ids

logger = logging.getLogger(__name__)

# What the list page shows of the settings, with the value of one that was never saved.
LIST_SETTINGS = {"reseller_panel_base_url": "", "reseller_pg_panel_base_url": "", "show_reseller_apply": "1"}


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

        from app.services.pg_overview import admin_usage_snapshot
        from app.services.platform_identity import is_explicit_owner_staff
        from app.services.representative_unification import (
            RepresentativeUnifyError,
            assert_live_parent_for_child,
        )
        from app.services.users import get_setting_values

        try:
            await assert_live_parent_for_child(session, staff)
        except RepresentativeUnifyError:
            raise HTTPException(status_code=403, detail="forbidden") from None

        if not is_explicit_owner_staff(staff):
            return await children_page(request, session, staff, render=render)

        result = await session.execute(
            select(BotUser, ResellerProfile)
            .join(ResellerProfile, ResellerProfile.user_id == BotUser.id)
            .order_by(ResellerProfile.id.desc())
        )
        rows = result.all()
        from app.services.color_tags import (
            color_tag_meta,
            color_tags_for_ui,
            effective_color_tag,
            normalize_color_filter,
        )

        color_filter = normalize_color_filter(request.query_params.get("color"))
        if color_filter:
            rows = [
                pair
                for pair in rows
                if effective_color_tag(pair[0]) == color_filter
            ]

        search_q = ""
        try:
            from app.services.list_query import filter_by_search, normalize_search_q
            from app.services.user_search import clean_handle

            search_q = normalize_search_q(request.query_params.get("q"))
            if search_q:
                rows = filter_by_search(
                    rows,
                    clean_handle(search_q),
                    lambda pair: (
                        pair[0].id,
                        pair[0].telegram_id,
                        pair[0].username,
                        pair[0].full_name,
                        pair[0].role,
                        pair[1].web_username,
                        pair[1].bot_username,
                        pair[1].pg_admin_username,
                        pair[1].billing_mode,
                    ),
                )
        except Exception:
            search_q = (request.query_params.get("q") or "").strip()
        # One-time PAYG→wallet link; only auto-restore wrongful legacy suspend on first merge
        try:
            from app.services.billing import ensure_payg_shop_wallet, is_payg
            from app.services.billing_suspend import restore_payg_reseller

            touched = False
            for _user, profile in rows:
                if not is_payg(profile):
                    continue
                was_linked = bool(getattr(profile, "payg_wallet_linked", False))
                _u, bal = await ensure_payg_shop_wallet(session, profile)
                touched = True
                if (
                    (not was_linked)
                    and bal > 0
                    and profile.billing_suspended_at is not None
                ):
                    try:
                        await restore_payg_reseller(session, profile, commit=False)
                    except Exception:
                        logging.getLogger(__name__).debug(
                            "list auto-restore failed", exc_info=True
                        )
            if touched:
                await session.commit()
        except Exception:
            try:
                await session.rollback()
            except Exception:
                logger.debug("resellers_page: ignored failure", exc_info=True)
        roles = []
        reseller_usage: dict = {}
        roles_at_risk: list = []
        try:
            roles = await get_pg().get_admin_roles_with_limits()
        except Exception:
            roles = []
        try:
            pg = get_pg()
            admins = await pg.get_admins()
            if not admins:
                admins = await pg.get_admins_simple()
            roles_by_id = {
                int(r.get("id")): r
                for r in (roles or [])
                if isinstance(r, dict) and r.get("id") is not None
            }
            by_name = {
                str(a.get("username") or "").strip().lower(): a
                for a in (admins or [])
                if isinstance(a, dict) and a.get("username")
            }
            for _user, profile in rows:
                uname = str(profile.pg_admin_username or "").strip().lower()
                if not uname:
                    continue
                admin = by_name.get(uname)
                if not isinstance(admin, dict):
                    continue
                role = admin.get("role") if isinstance(admin.get("role"), dict) else None
                if role is None:
                    rid = admin.get("role_id") or profile.pg_role_id
                    try:
                        role = roles_by_id.get(int(rid)) if rid is not None else None
                    except (TypeError, ValueError):
                        role = None
                reseller_usage[int(profile.user_id)] = admin_usage_snapshot(admin, role)
            # A savepoint: a full rollback would expire the rows this page still renders.
            async with session.begin_nested():
                roles_at_risk = await risky_roles(session, admins or [], roles)
        except Exception:
            # The list still renders without live usage and role warnings.
            logger.warning("live usage of representatives unavailable", exc_info=True)
        stored = await get_setting_values(session, LIST_SETTINGS)
        custom_url = stored["reseller_panel_base_url"].strip()
        default_url = await default_reseller_panel_base_url()
        panel_url = custom_url.rstrip("/") or default_url
        custom_pg_url = stored["reseller_pg_panel_base_url"].strip()
        pg_panel_url = reseller_pg_panel_url(custom_pg_url)
        default_pg_url = reseller_pg_panel_url("")
        show_reseller_apply = stored["show_reseller_apply"]
        try:
            reseller_plans = await list_active_reseller_plans(session)
        except Exception:
            reseller_plans = []
        oversold_shop_ids: list[int] = []
        try:
            oversold_shop_ids = await list_oversold_shop_ids(session)
        except SQLAlchemyError:
            # The warning is optional; the list page still renders without it.
            logging.getLogger(__name__).warning("oversold shop list failed", exc_info=True)
            await rollback_quiet(session)
        child_links = await sub_representative_links(session, [int(u.id) for u, _p in rows])
        shop_holds = await shop_hold_rows(session, staff, [int(u.id) for u, _p in rows])
        return render(
            request,
            "resellers.html",
            {
                "staff": staff,
                "rows": rows,
                "reseller_usage": reseller_usage,
                "oversold_shop_ids": oversold_shop_ids,
                "roles_at_risk": roles_at_risk,
                "uncapped_children": await uncapped_children(session),
                "child_links": child_links,
                "person_tags": await representative_tags(
                    session, staff, rows, held=shop_holds,
                    switched_off={user_id for user_id, link in child_links.items() if not link.is_on},
                ),
                "identity_issues": await list_shop_identity_issues(session),
                "waiting_applications": await count_waiting_applications(session),
                "tabs": _tabs("list"),
                "tab": "list",
                "feature_perms": FEATURE_PERMS,
                "pg_roles": roles,
                "reseller_plans": reseller_plans,
                "can_set_children_right": is_explicit_owner_staff(staff),
                "panel_url": panel_url,
                "custom_panel_url": custom_url,
                "default_panel_url": default_url,
                "using_custom_panel_url": bool(custom_url),
                "pg_panel_url": pg_panel_url,
                "custom_pg_panel_url": custom_pg_url,
                "default_pg_panel_url": default_pg_url,
                "using_custom_pg_panel_url": bool(custom_pg_url),
                "show_reseller_apply": show_reseller_apply,
                "flash_ok": request.query_params.get("ok"),
                "flash_err": request.query_params.get("err"),
                "open_edit": parse_record_id(request.query_params.get("edit")),
                "q": search_q,
                "color_filter": color_filter,
                "color_tags": color_tags_for_ui(),
                "color_tag_meta": color_tag_meta,
                "can_hold_shops": may_hold_shops(staff),
                "shop_holds": shop_holds,
            },
        )

    @app.post("/resellers/panel-url")
    async def reseller_panel_url_save(
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        _require_rep_mgmt(staff)
        from app.services.users import set_setting

        form = await request.form()
        bot_url = str(form.get("reseller_panel_base_url") or "").strip().rstrip("/")
        pg_url = normalize_pg_base_url(str(form.get("reseller_pg_panel_base_url") or ""))
        show_apply = "1" if str(form.get("show_reseller_apply") or "") in {
            "1", "on", "true", "yes"
        } else "0"
        await set_setting(session, "reseller_panel_base_url", bot_url)
        await set_setting(session, "reseller_pg_panel_base_url", pg_url)
        await set_setting(session, "show_reseller_apply", show_apply)
        return RedirectResponse(
            f"/resellers?ok={_q('تنظیمات نمایندگی ذخیره شد')}",
            status_code=303,
        )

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
            )
        except Exception as e:
            return RedirectResponse(f"/resellers?err={_q(str(e))}", status_code=303)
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
                "tabs": _tabs("apps"),
                "tab": "apps",
                "flash_ok": request.query_params.get("ok"),
                "flash_err": request.query_params.get("err"),
            },
        )

    @app.post("/resellers/applications/{app_id}/approve")
    async def reseller_app_approve(
        app_id: int,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        _require_rep_mgmt(staff)
        app = await get_application(session, app_id)
        if not app:
            return RedirectResponse(f"/resellers/applications?err={_q('یافت نشد')}", status_code=303)
        try:
            creds = await approve_application(
                session,
                app,
                reviewer_tg=0,
                panel_base_url=await get_reseller_panel_base_url(session),
            )
        except Exception as e:
            return RedirectResponse(
                f"/resellers/applications?err={_q(str(e))}", status_code=303
            )
        delivered = await tell_applicant_approved(session, app.user_id, creds)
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
            return RedirectResponse(
                f"/resellers/applications?err={_q(str(e))}", status_code=303
            )
        await tell_applicant_rejected(session, app.user_id, refunded=refunded)
        done = f"رد شد — {rejection_note(refunded)}" if refunded else "رد شد"
        return RedirectResponse(f"/resellers/applications?ok={_q(done)}", status_code=303)
