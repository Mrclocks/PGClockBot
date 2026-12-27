"""PasarGuard admins: create, panel access, subscription and removal."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.exc import SQLAlchemyError

from app.api.pg_page_common import _load_failure, _pg_ctx, _pg_err, _q
from app.api.pg_route_support import panel_error_text
from app.services.date_display import format_date
from app.services.db_safe import rollback_quiet
from app.services.pasarguard import (
    get_pg,
)
from app.services.pg_access import (
    staff_may_change_pg_admins,
    staff_may_delete_pg_admin,
)
from app.services.pg_admin_create import NewAdminForm, apply_checked_admin_fields
from app.services.pg_admin_visibility import (
    ADMIN_OUT_OF_SCOPE,
    admin_in_scope,
    forget_admin_creation,
    load_admin_scope,
    record_admin_creation,
    visible_admins,
)
from app.services.package_fit import assert_not_a_shops_package_change
from app.services.pg_connection_form import PgConnectionError, verify_admin_api_key
from app.services.pg_role_ceiling import roles_within_creator
from app.services.new_shop_children import choice_from_form
from app.services.platform_identity import is_explicit_owner_staff
from app.services.shop_closing import handed_over_note
from app.services.redact import user_safe_error
from app.services.volume_allocation import apply_create_form_oversell

logger = logging.getLogger(__name__)


PG_ADMIN_DELETE_DENIED_MSG = "حساب پاسارگاردی که پنل با آن وصل است اجازهٔ حذف ادمین ندارد؛ چیزی حذف نشد."


def register_pg_admin_pages(app: FastAPI, *, render, require_pg_perm, get_db) -> None:  # noqa: C901 - moved unchanged; simplifying it is separate work
    @app.get("/pg/admins", response_class=HTMLResponse)
    async def pg_admins(
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_admins")),
        session=Depends(get_db),
    ):
        from app.services.pg_overview import read_admin_usage
        from app.services.pg_staff_access import (
            purge_orphaned_staff_access,
            web_access_status_map,
        )
        from app.services.resellers import (
            FEATURE_PERMS,
            ensure_current_capacity_reseller_plan,
            list_reseller_plans,
        )

        err = request.query_params.get("err")
        load_err = ""
        ok = request.query_params.get("ok")
        admins = []
        roles = []
        web_status: dict = {}
        viewer_admin = ""
        reseller_plans = []
        admin_usage: dict = {}
        try:
            try:
                await ensure_current_capacity_reseller_plan(session)
                await session.commit()
            except Exception:
                import logging

                logging.getLogger(__name__).exception(
                    "ensure current_capacity plan failed on /pg/admins"
                )
                try:
                    await session.rollback()
                except Exception:
                    logger.debug("pg_admins: ignored failure", exc_info=True)
            # Drop web rows for PG admins that no longer exist in PasarGuard
            try:
                await purge_orphaned_staff_access(session, sees_every_admin=bool(staff.get("pg_is_owner")))
            except Exception:
                logger.debug("pg_admins: ignored failure", exc_info=True)
            pg = get_pg()
            admins = await pg.get_admins()
            if not admins:
                admins = await pg.get_admins_simple()
            # PasarGuard lists every admin to any account that may read admins; keep this account's own.
            scope = await load_admin_scope(pg)
            viewer_admin = (scope.viewer_username or "").strip().lower()
            admins = await visible_admins(session, scope, [a for a in admins or [] if isinstance(a, dict)])
            roles = await pg.get_admin_roles()
            roles_by_id = {
                int(r.get("id")): r
                for r in (roles or [])
                if isinstance(r, dict) and r.get("id") is not None
            }
            names = [
                str(a.get("username") or "").strip()
                for a in (admins or [])
                if a.get("username")
            ]
            web_status = await web_access_status_map(session, names)
            reseller_plans = [p for p in await list_reseller_plans(session) if p.is_active]
            admin_usage = await read_admin_usage(pg, admins, roles_by_id)
        except Exception as e:
            load_err = _load_failure(e)
        return render(
            request,
            "pg_admins.html",
            _pg_ctx(
                staff,
                admins=admins,
                # The create form offers only roles the bot's own panel account may hand on.
                pg_roles=await roles_within_creator(get_pg(), roles or []),
                web_status=web_status,
                admin_usage=admin_usage,
                reseller_plans=reseller_plans,
                feature_perms=FEATURE_PERMS,
                owner_can_toggle_oversell=is_explicit_owner_staff(staff),
                can_edit_admins=staff_may_change_pg_admins(staff, "update"),
                can_reset_admins=staff_may_change_pg_admins(staff, "reset_usage"),
                viewer_admin=viewer_admin,
                flash_err=err or (load_err if admins else None),
                load_err=load_err,
                flash_ok=ok,
                active="pg_admins",
            ),
        )

    async def _admin_scope_refusal(session, username: str) -> RedirectResponse | None:
        """Refuse an action on an admin the bot's panel account neither owns the panel for nor manages."""
        if await admin_in_scope(session, await load_admin_scope(get_pg()), username):
            return None
        return RedirectResponse(f"/pg/admins?err={_q(ADMIN_OUT_OF_SCOPE)}", status_code=303)

    async def _remember_created_admin(session, pg_username: str, *, created_by: Any) -> None:
        """Record the new admin so a non-owner panel account keeps listing it; the admin exists either way."""
        try:
            await record_admin_creation(session, pg_username=pg_username, created_by=created_by)
            await session.commit()
        except SQLAlchemyError:
            logger.warning("could not record the new PasarGuard admin %s", pg_username, exc_info=True)
            await rollback_quiet(session)

    async def _delete_revoked_shop_admin(pg_username: str, info: dict, notes: list[str]) -> bool:
        """Whether a revoked shop's PasarGuard admin is gone: the revoke deleted it, or a direct delete did."""
        if not info.get("pg_admin_deleted"):
            # Profile removed; PG may already be gone — try direct delete
            try:
                await get_pg().delete_admin(pg_username)
            except Exception:
                notes.append("ادمین پاسارگارد از قبل نبود یا حذف نشد")
                return False
        notes.append("ادمین پاسارگارد حذف شد")
        return True

    async def _forget_created_admin(session, pg_username: str) -> None:
        """Drop the creation record of an admin the panel no longer has; the delete stands either way."""
        try:
            await forget_admin_creation(session, pg_username=pg_username)
            await session.commit()
        except SQLAlchemyError:
            logger.warning("could not forget the deleted PasarGuard admin %s", pg_username, exc_info=True)
            await rollback_quiet(session)

    @app.post("/pg/admins")
    async def pg_admins_create(
        request: Request,
        username: str = Form(...),
        password: str = Form(...),
        staff: dict = Depends(require_pg_perm("pg_admins")),
        session=Depends(get_db),
    ):
        form = await request.form()
        role_raw = str(form.get("role_id") or "").strip()
        note = str(form.get("note") or "").strip()
        # as_reseller: checkbox absent when OFF (default UI is OFF / fields hidden)
        as_reseller = str(form.get("as_reseller") or "").strip().lower() in {
            "1",
            "on",
            "true",
            "yes",
        }
        grant_web = str(form.get("grant_web") or "").strip().lower() in {
            "1",
            "on",
            "true",
            "yes",
        }
        plan_raw = str(form.get("plan_id") or "").strip()
        share_pg = str(form.get("share_pg_panel_url") or "").strip().lower() in {
            "1",
            "on",
            "true",
            "yes",
        }
        data_limit_gb = str(form.get("data_limit_gb") or "").strip()
        max_users = str(form.get("max_users") or "").strip()
        max_hwid = str(form.get("max_hwid_per_user") or "").strip()
        from app.services.credential_policy import validate_credentials
        from app.services.resellers import (
            DEFAULT_FEATURE_PERMS,
            FEATURE_PERMS,
            join_perms,
            normalize_feature_perms,
        )

        # Reject early with clear Persian causes (PasarGuard username+password rules)
        uname, cerr = validate_credentials(username, password, lowercase_username=False)
        if cerr:
            return RedirectResponse(f"/pg/admins?err={_q(cerr)}", status_code=303)
        if as_reseller and not plan_raw.isdigit():
            return RedirectResponse(
                f"/pg/admins?err={_q('برای ساخت به‌عنوان نماینده، انتخاب پلن نمایندگی الزامی است')}",
                status_code=303,
            )
        reseller_perms = None
        if as_reseller:
            selected = [key for key, _ in FEATURE_PERMS if form.get(f"perm_{key}")]
            reseller_perms = normalize_feature_perms(
                join_perms(selected) or DEFAULT_FEATURE_PERMS
            )
        payload: dict = {
            "username": uname,
            "password": password,
            "note": note or "created from PGClockBot",
        }
        try:
            await apply_checked_admin_fields(
                get_pg(),
                payload,
                NewAdminForm(
                    role_raw=role_raw,
                    sudo_requested=bool(form.get("is_sudo")),
                    data_limit_gb=data_limit_gb,
                    max_users=max_users,
                    max_hwid_per_user=max_hwid,
                ),
            )
        except ValueError as exc:
            return RedirectResponse(f"/pg/admins?err={_q(str(exc))}", status_code=303)
        try:
            await get_pg().create_admin(payload)
        except Exception as e:
            # Do not retry without role_id / with elevated flags — fail closed.
            return RedirectResponse(f"/pg/admins?err={_pg_err(e)}", status_code=303)
        await _remember_created_admin(session, uname, created_by=staff.get("pg_admin_username"))

        msg = f"ادمین «{uname}» در پاسارگارد ساخته شد"
        # One web path only: reseller XOR pg_staff (never both)
        if as_reseller:
            from app.db.models import ResellerPlan
            from app.services.pg_admin_subscription import is_current_capacity_plan
            from app.services.resellers import provision_existing_pg_admin

            create_plan = await session.get(ResellerPlan, int(plan_raw))
            if create_plan is None or not create_plan.is_active:
                return RedirectResponse(
                    f"/pg/admins?err={_q(f'{msg} — ولی نمایندگی ساخته نشد: پلن نمایندگی معتبر نیست')}",
                    status_code=303,
                )
            if is_current_capacity_plan(create_plan):
                return RedirectResponse(
                    f"/pg/admins?err={_q(f'{msg} — پلن «ظرفیت فعلی» فقط برای اعطای نماینده به ادمین از قبل موجود است؛ از «اعطای نماینده» استفاده کنید')}",
                    status_code=303,
                )

            _profile, hint, werr = await provision_existing_pg_admin(
                session,
                pg_username=uname,
                web_username=uname,
                password=password,
                plan_id=int(plan_raw),
                note=note or "auto reseller from create admin",
                web_permissions=reseller_perms,
                share_pg_panel_url=share_pg,
                may_create_children=choice_from_form(form, staff),
            )
            if werr:
                return RedirectResponse(
                    f"/pg/admins?err={_q(f'{msg} — {werr}')}",
                    status_code=303,
                )
            await apply_create_form_oversell(
                session, _profile.user_id if _profile else None,
                form_value=form.get("allow_volume_oversell"), actor_is_owner=is_explicit_owner_staff(staff),
            )
            msg += " و به‌عنوان نماینده (پنل ربات + پاسارگارد) فعال شد"
            if hint:
                msg += " — ربات شخصی را از تنظیمات فروشگاه راه‌اندازی کنید"
        elif grant_web:
            from app.services.pg_staff_access import grant_web_access

            row, werr = await grant_web_access(
                session,
                pg_username=uname,
                web_username=uname,
                password=password,
                note=note or "auto from create admin",
                is_active=True,
            )
            if werr:
                return RedirectResponse(
                    f"/pg/admins?err={_q(f'{msg} — ولی دسترسی وب ساخته نشد: {werr}')}",
                    status_code=303,
                )
            msg += " و دسترسی وب ادمین فرعی (فقط پاسارگارد) فعال شد"
        return RedirectResponse(f"/pg/admins?ok={_q(msg)}", status_code=303)

    @app.post("/pg/admins/{username}/web-access")
    async def pg_admins_web_access_legacy(
        username: str,
        staff: dict = Depends(require_pg_perm("pg_admins")),
    ):
        """Phase D2 Q2: old single grant path hard-fails (no silent alias/conversion)."""
        return RedirectResponse(
            f"/pg/admins?err={_q('این مسیر منسوخ شده است — از «اعطای ادمین فرعی» یا «اعطای نماینده» استفاده کنید')}",
            status_code=303,
        )

    @app.post("/pg/admins/{username}/web-access/staff")
    async def pg_admins_web_access_staff(  # noqa: C901 - moved unchanged; simplifying it is separate work
        username: str,
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_admins")),
        session=Depends(get_db),
    ):
        """PG-only secondary admin (pg_staff) — never creates a reseller."""
        if (refusal := await _admin_scope_refusal(session, username)) is not None:
            return refusal
        from app.services.pg_staff_access import (
            access_by_pg_username,
            classify_pg_admin_dict,
            grant_web_access_with_plan,
            update_web_access,
        )

        form = await request.form()
        web_password = str(form.get("web_password") or "")
        note = str(form.get("note") or "").strip()
        plan_raw = str(form.get("plan_id") or "").strip()
        plan_id = int(plan_raw) if plan_raw.isdigit() else None
        # D3 Q1 A: explicit confirm-align checkbox (never silent rename)
        confirm_align = str(form.get("confirm_align") or "").strip().lower() in {
            "1",
            "on",
            "true",
            "yes",
        }
        clear_api_key = str(form.get("clear_pg_api_key") or "").strip().lower() in {
            "1",
            "on",
            "true",
            "yes",
        }
        new_api_key = str(form.get("pg_api_key") or "").strip()
        pg_u = (username or "").strip()
        if not pg_u:
            return RedirectResponse(f"/pg/admins?err={_q('نام ادمین نامعتبر است')}", status_code=303)
        # D2: web username must match PG username (Q1: error-only — form locks to pg_u)
        web_username = str(form.get("web_username") or pg_u).strip() or pg_u
        try:
            admin = await get_pg().get_admin(pg_u)
        except Exception as e:
            return RedirectResponse(f"/pg/admins?err={_q(panel_error_text(e))}", status_code=303)
        if not admin:
            return RedirectResponse(
                f"/pg/admins?err={_q('این ادمین در پاسارگارد یافت نشد')}",
                status_code=303,
            )
        if classify_pg_admin_dict(admin) == "disabled":
            return RedirectResponse(
                f"/pg/admins?err={_q('این ادمین در پاسارگارد غیرفعال است — ابتدا فعالش کنید')}",
                status_code=303,
            )

        if new_api_key and not clear_api_key:
            try:
                new_api_key = await verify_admin_api_key(new_api_key, pg_u)
            except PgConnectionError as e:
                return RedirectResponse(f"/pg/admins?err={_q(str(e))}", status_code=303)

        existing = await access_by_pg_username(session, pg_u)
        if existing:
            # Preserve is_active on edit — use toggle for enable/disable
            row, err = await update_web_access(
                session,
                pg_username=pg_u,
                web_username=web_username,
                password=web_password,
                note=note,
                is_active=None,
                confirm_align=confirm_align,
            )
            if err:
                return RedirectResponse(f"/pg/admins?err={_q(err)}", status_code=303)
            if row and (clear_api_key or new_api_key):
                from app.services.pg_staff_access import store_staff_pg_api_key

                api_err = store_staff_pg_api_key(
                    row,
                    api_key=new_api_key if not clear_api_key else None,
                    clear=clear_api_key,
                )
                if api_err:
                    return RedirectResponse(f"/pg/admins?err={_q(api_err)}", status_code=303)
                await session.commit()
            if plan_id and row:
                from app.db.models import ResellerPlan
                from app.services.pg_admin_subscription import (
                    is_subscription_plan,
                    start_or_refresh_subscription,
                )

                plan = await session.get(ResellerPlan, int(plan_id))
                if plan and is_subscription_plan(plan):
                    try:
                        await start_or_refresh_subscription(
                            session,
                            pg_username=pg_u,
                            plan=plan,
                            reset_extras=False,
                            apply_pg_limits=True,
                        )
                        await session.commit()
                    except Exception as e:
                        logger.warning("Subscription apply failed", exc_info=True)
                        err = f"ذخیره شد ولی اشتراک زمانی اعمال نشد: {user_safe_error(e)}"
        else:
            row, err = await grant_web_access_with_plan(
                session,
                pg_username=pg_u,
                web_username=web_username,
                password=web_password,
                plan_id=plan_id,
                note=note,
                is_active=True,
            )
            if not err and row and new_api_key:
                from app.services.pg_staff_access import store_staff_pg_api_key

                api_err = store_staff_pg_api_key(row, api_key=new_api_key)
                if api_err:
                    return RedirectResponse(f"/pg/admins?err={_q(api_err)}", status_code=303)
                await session.commit()
        if err:
            return RedirectResponse(f"/pg/admins?err={_q(err)}", status_code=303)
        uname = row.web_username if row else web_username
        msg = f"دسترسی ادمین فرعی «{uname}» ذخیره شد — فقط منوی پاسارگارد (بدون فروشگاه)"
        return RedirectResponse(f"/pg/admins?ok={_q(msg)}", status_code=303)

    @app.post("/pg/admins/{username}/subscription/renew")
    async def pg_admins_subscription_renew(
        username: str,
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_admins")),
        session=Depends(get_db),
    ):
        """Owner extends / restores a time-limited PG admin (reseller or staff). No wallet charge."""
        if (refusal := await _admin_scope_refusal(session, username)) is not None:
            return refusal
        from app.db.models import ResellerPlan
        from app.services.pg_admin_subscription import (
            get_or_create_subscription,
            get_subscription,
            is_subscription_plan,
            renew_subscription,
        )

        pg_u = (username or "").strip()
        if not pg_u:
            return RedirectResponse(f"/pg/admins?err={_q('نام ادمین نامعتبر است')}", status_code=303)
        form = await request.form()
        plan_raw = str(form.get("plan_id") or "").strip()
        sub = await get_subscription(session, pg_u)
        plan_id = int(plan_raw) if plan_raw.isdigit() else (sub.plan_id if sub else None)
        if not plan_id:
            return RedirectResponse(
                f"/pg/admins?err={_q('پلن اشتراک برای تمدید مشخص نیست')}",
                status_code=303,
            )
        plan = await session.get(ResellerPlan, int(plan_id))
        if not plan or not is_subscription_plan(plan):
            return RedirectResponse(
                f"/pg/admins?err={_q('پلن اشتراک معتبر نیست')}",
                status_code=303,
            )
        try:
            sub = await get_or_create_subscription(session, pg_u)
            await assert_not_a_shops_package_change(session, sub, plan)
            result = await renew_subscription(
                session,
                sub=sub,
                plan=plan,
                payer=None,
                charge_wallet=False,
                moving=bool(sub.plan_id) and int(sub.plan_id) != int(plan.id),
            )
        except ValueError as e:
            return RedirectResponse(f"/pg/admins?err={_q(e)}", status_code=303)
        except Exception as e:
            return RedirectResponse(f"/pg/admins?err={_q(panel_error_text(e))}", status_code=303)
        exp = result.get("expires_at")
        exp_s = format_date(exp) if exp is not None else "بدون انقضا"
        return RedirectResponse(
            f"/pg/admins?ok={_q(f'اشتراک «{pg_u}» تمدید شد — انقضا: {exp_s}؛ مصرف ادمین صفر شد و مصرف کاربران دست‌نخورده ماند' + (' — ' + ' '.join(result.get('warnings') or []) if result.get('warnings') else ''))}",
            status_code=303,
        )

    @app.post("/pg/admins/{username}/web-access/reseller")
    async def pg_admins_web_access_reseller(
        username: str,
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_admins")),
        session=Depends(get_db),
    ):
        """Shop reseller grant — refuses when pg_staff row exists (no conversion)."""
        if (refusal := await _admin_scope_refusal(session, username)) is not None:
            return refusal
        from app.services.pg_staff_access import classify_pg_admin_dict
        from app.services.resellers import provision_existing_pg_admin

        form = await request.form()
        web_password = str(form.get("web_password") or "")
        note = str(form.get("note") or "").strip()
        plan_raw = str(form.get("plan_id") or "").strip()
        pg_u = (username or "").strip()
        if not pg_u:
            return RedirectResponse(f"/pg/admins?err={_q('نام ادمین نامعتبر است')}", status_code=303)
        web_username = str(form.get("web_username") or pg_u).strip() or pg_u
        if not plan_raw.isdigit():
            return RedirectResponse(
                f"/pg/admins?err={_q('انتخاب پلن نمایندگی الزامی است')}",
                status_code=303,
            )
        try:
            admin = await get_pg().get_admin(pg_u)
        except Exception as e:
            return RedirectResponse(f"/pg/admins?err={_q(panel_error_text(e))}", status_code=303)
        if not admin:
            return RedirectResponse(
                f"/pg/admins?err={_q('این ادمین در پاسارگارد یافت نشد')}",
                status_code=303,
            )
        if classify_pg_admin_dict(admin) == "disabled":
            return RedirectResponse(
                f"/pg/admins?err={_q('این ادمین در پاسارگارد غیرفعال است — ابتدا فعالش کنید')}",
                status_code=303,
            )

        profile, _hint, err = await provision_existing_pg_admin(
            session,
            pg_username=pg_u,
            web_username=web_username,
            password=web_password,
            plan_id=int(plan_raw),
            note=note,
            confirm_mode_change=bool(form.get("confirm_billing_mode_change")),
            may_create_children=choice_from_form(form, staff),
        )
        if err:
            return RedirectResponse(f"/pg/admins?err={_q(err)}", status_code=303)
        await apply_create_form_oversell(
            session, profile.user_id if profile else None,
            form_value=form.get("allow_volume_oversell"), actor_is_owner=is_explicit_owner_staff(staff),
        )
        uname = profile.web_username if profile else web_username
        msg = (
            f"دسترسی وب‌پنل «{uname}» با پلن نمایندگی فعال شد — "
            "مثل نماینده می‌تواند ربات و فروشگاه را تنظیم کند"
        )
        return RedirectResponse(f"/pg/admins?ok={_q(msg)}", status_code=303)

    @app.post("/pg/admins/{username}/convert-to-reseller")
    async def pg_admins_convert_to_reseller(
        username: str,
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_admins")),
        session=Depends(get_db),
    ):
        """Explicit Owner action: pg_staff → reseller (never silent)."""
        if (refusal := await _admin_scope_refusal(session, username)) is not None:
            return refusal
        from app.services.resellers import convert_staff_to_reseller

        form = await request.form()
        plan_raw = str(form.get("plan_id") or "").strip()
        web_password = str(form.get("web_password") or "")
        note = str(form.get("note") or "").strip()
        pg_u = (username or "").strip()
        if not pg_u:
            return RedirectResponse(f"/pg/admins?err={_q('نام ادمین نامعتبر است')}", status_code=303)
        if not plan_raw.isdigit():
            return RedirectResponse(
                f"/pg/admins?err={_q('انتخاب پلن نمایندگی الزامی است')}",
                status_code=303,
            )
        _profile, hint, err = await convert_staff_to_reseller(
            session,
            pg_username=pg_u,
            plan_id=int(plan_raw),
            password=web_password,
            note=note,
            may_create_children=choice_from_form(form, staff),
        )
        if err:
            return RedirectResponse(f"/pg/admins?err={_q(err)}", status_code=303)
        await apply_create_form_oversell(
            session, _profile.user_id if _profile else None,
            form_value=form.get("allow_volume_oversell"), actor_is_owner=is_explicit_owner_staff(staff),
        )
        msg = (
            f"ادمین فرعی «{pg_u}» به نماینده تبدیل شد "
            "(دسترسی ادمین فرعی حذف و پنل ربات/فروشگاه فعال شد)"
        )
        if hint:
            msg += " — ربات شخصی را از تنظیمات فروشگاه راه‌اندازی کنید"
        return RedirectResponse(f"/pg/admins?ok={_q(msg)}", status_code=303)

    @app.post("/pg/admins/{username}/web-access/revoke")
    async def pg_admins_web_access_revoke(
        username: str,
        staff: dict = Depends(require_pg_perm("pg_admins")),
        session=Depends(get_db),
    ):
        if (refusal := await _admin_scope_refusal(session, username)) is not None:
            return refusal
        from app.services.pg_staff_access import revoke_web_access

        ok = await revoke_web_access(session, username)
        if not ok:
            return RedirectResponse(
                f"/pg/admins?err={_q('دسترسی وب برای این ادمین وجود نداشت')}",
                status_code=303,
            )
        return RedirectResponse(f"/pg/admins?ok={_q('دسترسی وب‌پنل حذف شد')}", status_code=303)

    @app.post("/pg/admins/{username}/web-access/toggle")
    async def pg_admins_web_access_toggle(
        username: str,
        staff: dict = Depends(require_pg_perm("pg_admins")),
        session=Depends(get_db),
    ):
        if (refusal := await _admin_scope_refusal(session, username)) is not None:
            return refusal
        from app.services.pg_staff_access import (
            access_by_pg_username,
            reseller_by_pg_username,
            set_active,
        )

        row = await access_by_pg_username(session, username)
        if not row:
            return RedirectResponse(
                f"/pg/admins?err={_q('دسترسی وب برای این ادمین وجود ندارد')}",
                status_code=303,
            )
        if await reseller_by_pg_username(session, username):
            return RedirectResponse(
                f"/pg/admins?err={_q('این ادمین به نماینده متصل است؛ از بخش نمایندگان مدیریت کنید')}",
                status_code=303,
            )
        was_active = bool(row.is_active)
        ok = await set_active(session, username, not was_active)
        if not ok:
            return RedirectResponse(
                f"/pg/admins?err={_q('تغییر وضعیت ممکن نشد')}",
                status_code=303,
            )
        msg = "دسترسی وب غیرفعال شد" if was_active else "دسترسی وب فعال شد"
        return RedirectResponse(f"/pg/admins?ok={_q(msg)}", status_code=303)

    @app.post("/pg/admins/{username}/delete")
    async def pg_admins_delete(
        request: Request,
        username: str,
        staff: dict = Depends(require_pg_perm("pg_admins")),
        session=Depends(get_db),
    ):
        if (refusal := await _admin_scope_refusal(session, username)) is not None:
            return refusal
        from app.services.pg_staff_access import (
            access_by_pg_username,
            reseller_by_pg_username,
            revoke_web_access,
        )
        from app.services.resellers import notify_reseller_revoked, revoke_reseller

        form = await request.form()
        from app.services.delete_reason import delete_reason_too_short, extract_delete_reason

        reason = extract_delete_reason(form)
        if delete_reason_too_short(reason):
            return RedirectResponse(
                f"/pg/admins?err={_q('علت حذف ادمین الزامی است (حداقل ۳ کاراکتر)')}",
                status_code=303,
            )

        pg_u = (username or "").strip()
        if not pg_u:
            return RedirectResponse(f"/pg/admins?err={_q('نام ادمین نامعتبر است')}", status_code=303)
        if not staff_may_delete_pg_admin(staff):
            return RedirectResponse(f"/pg/admins?err={_q(PG_ADMIN_DELETE_DENIED_MSG)}", status_code=303)

        reseller = await reseller_by_pg_username(session, pg_u)
        staff_row = await access_by_pg_username(session, pg_u)
        notes: list[str] = []
        panel_deleted = False

        if reseller is not None:
            # Cascade: removing PG admin removes linked shop/reseller path too
            try:
                info = await revoke_reseller(
                    session,
                    int(reseller.user_id),
                    delete_pg_admin=True,
                    reason=reason,
                )
                notes.append("نمایندگی/ربات فروشگاه هم حذف شد")
                notes.extend(filter(None, [handed_over_note(info)]))
                panel_deleted = await _delete_revoked_shop_admin(pg_u, info, notes)
                tg = info.get("telegram_id")
                if tg:
                    try:
                        await notify_reseller_revoked(int(tg), reason)
                    except Exception:
                        logger.debug("pg_admins_delete: ignored failure", exc_info=True)
            except Exception as e:
                return RedirectResponse(f"/pg/admins?err={_pg_err(e)}", status_code=303)
        else:
            try:
                await get_pg().delete_admin(pg_u)
                notes.append("ادمین پاسارگارد حذف شد")
                panel_deleted = True
            except Exception as e:
                return RedirectResponse(f"/pg/admins?err={_pg_err(e)}", status_code=303)
        if panel_deleted:
            await _forget_created_admin(session, pg_u)

        if staff_row is not None or await access_by_pg_username(session, pg_u):
            try:
                await revoke_web_access(session, pg_u)
                notes.append("دسترسی ادمین فرعی وب حذف شد")
            except Exception:
                logger.debug("pg_admins_delete: ignored failure", exc_info=True)

        msg = "حذف شد"
        if notes:
            msg += " — " + "؛ ".join(notes)
        return RedirectResponse(f"/pg/admins?ok={_q(msg)}", status_code=303)
