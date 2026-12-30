"""PasarGuard users: the list and the actions on one user."""

from __future__ import annotations

import asyncio
import logging
import time
from functools import partial

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.pg_page_common import (
    _assert_owned_user,
    _filter_groups,
    _filter_templates,
    _load_failure,
    _pg_ctx,
    _pg_err,
    _q,
    _staff_pg,
    staff_pg_client,
)
from app.api.pg_route_support import panel_error_text
from app.services.account_hold_guard import STAFF_HELD_REFUSAL, held_pg_user_ids
from app.services.action_reasons import ReasonRequired, log_reasoned_action, reason_from_form
from app.services.customer_action_notices import notify_customers, pg_user_targets
from app.services.db_safe import rollback_quiet
from app.services.list_query import parse_list_page
from app.services.pasarguard import (
    PasarGuardError,
    as_list,
    parse_group_ids,
    user_subscription_url,
)
from app.services.payg_gate import (
    reset_with_charge,
    switch_user_on,
    shop_rate_summary,
)
from app.services.pg_access import (
    staff_pg_action,
    staff_user_actions,
)
from app.services.pg_quota import (
    PgQuotaError,
    assert_can_mutate_owned_users,
)
from app.services.pg_user_ending import ENDING_DAYS
from app.services.pg_user_list import ENDING, PgUserPage, empty_user_page, parse_pg_user_query, read_user_page, status_tabs
from app.services.pg_user_owner import may_change_owner
from app.services.pg_user_scope import is_platform_pg_owner
from app.services.pg_user_renewal import renew_pg_user
from app.services.pg_user_write import CREATE_DENIED, EDIT_DENIED, must_use_template
from app.services.plans_catalog import parse_group_ids_from_form
from app.services.provision_gate import (
    reseller_id_from_staff,
)
from app.services.redact import user_safe_error
from app.services.service_freeze_guard import close_freezes_of_pg_user
from app.services.subscription_creation import create_subscription, may_name_customer
from app.services.subscription_customers import customers_of, linkable_usernames, panel_ids_of_customers
from app.services.subscription_link_store import staff_link_scope, store_revoked_link

logger = logging.getLogger(__name__)


USERS_LIST_DENIED_MSG = (
    "این حساب در پاسارگارد اجازهٔ دیدن فهرست کاربران را ندارد؛ "
    "فقط ساخت کاربر ممکن است."
)


def _pg_form_err(msg: str, *, modal: str, uid: str | int | None = None) -> RedirectResponse:
    url = f"/pg/users?form_err={_q(msg)}&modal={_q(modal)}"
    if uid is not None and str(uid).strip():
        url += f"&uid={_q(str(uid))}"
    return RedirectResponse(url, status_code=303)


async def _no_user_page(page: int) -> PgUserPage:
    """Stands in for the user list when the role may create users but not read them."""
    return empty_user_page(page)


def _is_permission_refusal(result: object) -> bool:
    """PasarGuard refused the read for this role (403), as opposed to failing."""
    return isinstance(result, PasarGuardError) and result.status_code == 403


TEMPLATES_UNREAD = "قالب‌ها از پاسارگارد خوانده نشد؛ صفحه را دوباره باز کنید."


def _no_templates_text(answer: object) -> str:
    """Why the window that creates from a template has none to offer."""
    if _is_permission_refusal(answer):
        return "نقش پاسارگارد شما قالب‌ها را نمی‌بیند."
    if isinstance(answer, Exception):
        logger.warning("pg users: PasarGuard templates fetch failed", exc_info=answer)
        return TEMPLATES_UNREAD
    return "قالبی برای شما نیست؛ قالب در پاسارگارد ساخته می‌شود."


def register_pg_user_pages(app: FastAPI, *, render, require_pg_perm, get_db) -> None:  # noqa: C901 - moved unchanged; simplifying it is separate work
    # ---- VPN users ----
    @app.get("/pg/users", response_class=HTMLResponse)
    async def pg_users(
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_users")),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.pg_read import staff_pg_read_client

        err = request.query_params.get("err")
        load_err = ""
        ok = request.query_params.get("ok")
        form_err = request.query_params.get("form_err")
        form_modal = (request.query_params.get("modal") or "").strip()
        form_uid = (request.query_params.get("uid") or "").strip()
        query = parse_pg_user_query(request.query_params, staff)
        page = parse_list_page(request.query_params.get("page"))
        shown = empty_user_page(page)
        templates: list[dict] = []
        groups: list[dict] = []
        groups_fetch_failed = False
        no_templates_text = TEMPLATES_UNREAD
        require_template = must_use_template(staff)
        try:
            pg = await staff_pg_read_client(session, staff)
            can_list_users = staff_user_actions(staff)["read"]
            # PasarGuard's own user form fills its pickers from the simple lists
            # (templates.read_simple, groups.read_simple), not the full pages.
            data, templates_raw, groups_raw = await asyncio.gather(
                read_user_page(pg, staff, query, page, ids_by_name=partial(panel_ids_of_customers, session, staff)) if can_list_users else _no_user_page(page),
                pg.get_user_templates_simple(),
                pg.get_groups_simple(),
                return_exceptions=True,
            )
            if not can_list_users:
                err = err or USERS_LIST_DENIED_MSG
            if isinstance(data, Exception):
                raise data
            shown = data

            if isinstance(templates_raw, list):
                templates = templates_raw
            elif isinstance(templates_raw, dict):
                templates = as_list(templates_raw, "templates") or []
            elif not isinstance(templates_raw, Exception):
                templates = []
            templates = _filter_templates(templates, staff)
            no_templates_text = "" if templates else _no_templates_text(templates_raw)

            if _is_permission_refusal(groups_raw):
                # The role has no groups.read_simple: no groups to choose, as in PasarGuard.
                groups = []
            elif isinstance(groups_raw, Exception):
                logger.warning(
                    "pg users: PasarGuard groups fetch failed",
                    exc_info=groups_raw,
                )
                groups_fetch_failed = True
                groups = []
            elif isinstance(groups_raw, list):
                groups = groups_raw
            elif isinstance(groups_raw, dict):
                groups = as_list(groups_raw, "groups") or []
            else:
                groups = []
            groups = _filter_groups(groups, staff)
            if groups_fetch_failed and not err:
                err = (
                    "خواندن گروه‌های پاسارگارد ناموفق بود؛ "
                    "ساخت سفارشی موقتاً غیرفعال است."
                )
        except Exception as e:
            load_err = _load_failure(e)
            groups_fetch_failed = True
        actions = staff_user_actions(staff)
        from app.services.plans_catalog import staff_must_select_groups

        # Custom create stays available when the allow-list is empty (panel may
        # bind groups). A failed group fetch must not look like "no groups".
        can_custom = (
            bool(actions["create"]) and (not require_template) and not groups_fetch_failed
        )
        can_template = bool(actions["create"]) and bool(templates)
        groups_required = (not groups_fetch_failed) and staff_must_select_groups(groups)
        customers = await customers_of(session, staff, shown.users)
        payg_rates = await shop_rate_summary(session, reseller_id_from_staff(staff))
        return render(
            request,
            "pg_users.html",
            _pg_ctx(
                staff,
                payg_rates=payg_rates,
                users=shown.users,
                customers=customers,
                linkable=await linkable_usernames(session, staff, shown.users, customers),
                templates=templates,
                no_templates_text=no_templates_text,
                groups=groups,
                groups_required=groups_required,
                query=query,
                status_tabs=status_tabs(query),
                q=query.q,
                pager=shown.pager,
                sort=query.sort,
                # The users that end soon are listed by their end date alone.
                sort_href=None if query.status == ENDING else query.sort_href,
                ending_days=ENDING_DAYS,
                page_href=query.href,
                flash_err=err or (load_err if shown.users else None),
                load_err=load_err,
                flash_ok=ok,
                form_err=form_err,
                form_modal=form_modal,
                form_uid=form_uid,
                can_create=actions["create"],
                can_name_customer=may_name_customer(staff),
                can_custom_create=can_custom,
                can_template_create=can_template,
                require_template=require_template,
                can_modify=actions["update"],
                can_delete=actions["delete"],
                can_reset=actions["reset_usage"],
                can_revoke=actions["revoke_sub"],
                can_disable=actions["disable"],
                can_enable=actions["enable"],
                can_see_devices=staff_pg_action(staff, "hwids", "read"),
                can_change_owner=may_change_owner(staff),
                can_run_bulk=is_platform_pg_owner(staff),
                active="pg_users",
            ),
        )

    @app.post("/pg/users")
    async def pg_users_create(
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_users")),
        session: AsyncSession = Depends(get_db),
    ):
        if not staff_user_actions(staff)["create"]:
            return RedirectResponse(f"/pg/users?err={_q(CREATE_DENIED)}", status_code=303)
        form = await request.form()
        # The comma field is what forms without the checkboxes send.
        ids = parse_group_ids_from_form(form) or parse_group_ids(str(form.get("group_ids") or ""))
        try:
            created = await create_subscription(
                session, await staff_pg_client(session, staff), staff, form, group_ids=ids,
                default_note=f"web panel · {staff.get('username') or 'staff'}",
                notify_customer=form.get("notify_customer") == "1",
            )
        except Exception as exc:  # noqa: BLE001 - the service settled the hold and charge; staff gets a safe message
            await rollback_quiet(session)
            return _pg_form_err(panel_error_text(exc), modal="create")
        failed = f"&err={_q(created.warning)}" if created.warning else ""
        return RedirectResponse(f"/pg/users?ok={_q(created.message)}{failed}", status_code=303)

    @app.get("/pg/users/{user_id}/link")
    async def pg_users_link(
        user_id: int,
        staff: dict = Depends(require_pg_perm("pg_users")),
        session: AsyncSession = Depends(get_db),
    ):
        from fastapi.responses import JSONResponse

        try:
            info = await _assert_owned_user(staff, user_id, session=session)
            if info is None:
                return JSONResponse({"ok": False, "error": "دسترسی ندارید"}, status_code=403)
            url = user_subscription_url(info)
            if not url:
                return JSONResponse({"ok": False, "error": "لینک اشتراک برای این کاربر یافت نشد"}, status_code=404)
            return JSONResponse(
                {
                    "ok": True,
                    "url": url,
                    "username": info.get("username") or "",
                }
            )
        except Exception as e:
            return JSONResponse(
                {"ok": False, "error": user_safe_error(e, fallback="دریافت لینک اشتراک ناموفق بود")},
                status_code=502,
            )

    @app.post("/pg/users/{user_id}/edit")
    async def pg_users_edit(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_pg_perm("pg_users")),
        session: AsyncSession = Depends(get_db),
    ):
        if not staff_user_actions(staff)["update"]:
            return RedirectResponse(f"/pg/users?err={_q(EDIT_DENIED)}", status_code=303)
        form = await request.form()
        try:
            current = await _assert_owned_user(staff, user_id, session=session)
            if current is None:
                return RedirectResponse(f"/pg/users?err={_q('دسترسی ندارید')}", status_code=303)
            renewed = await renew_pg_user(
                session, await staff_pg_client(session, staff), staff, {**current, "id": user_id}, form,
                group_ids=parse_group_ids_from_form(form, prefix="edit_group_"),
            )
        except Exception as exc:  # noqa: BLE001 - the service settled the hold and charges; staff gets a safe message
            await rollback_quiet(session)
            logger.warning("pg user edit failed user_id=%s", user_id, exc_info=True)
            return _pg_form_err(panel_error_text(exc), modal="edit", uid=user_id)
        failed = f"&err={_q(f'مصرف صفر نشد: {renewed.reset_error}')}" if renewed.reset_error else ""
        return RedirectResponse(f"/pg/users?ok={_q(renewed.message)}{failed}", status_code=303)

    async def _guard_owned_mutation(
        staff: dict, user_id: int, *, session: AsyncSession
    ) -> RedirectResponse | None:
        """Ownership + limited-admin write gate. Returns redirect on failure."""
        if await _assert_owned_user(staff, user_id, session=session) is None:
            return RedirectResponse(f"/pg/users?err={_q('دسترسی ندارید')}", status_code=303)
        try:
            await assert_can_mutate_owned_users(staff, session=session)
        except PgQuotaError as qe:
            return RedirectResponse(f"/pg/users?err={_q(qe.message)}", status_code=303)
        return None

    @app.post("/pg/users/{user_id}/disable")
    async def pg_users_disable(
        request: Request,
        user_id: int,
        staff: dict = Depends(require_pg_perm("pg_users")),
        session: AsyncSession = Depends(get_db),
    ):
        if not staff_user_actions(staff)["disable"]:
            return RedirectResponse(f"/pg/users?err={_q('اجازه ندارید')}", status_code=303)
        try:
            reason = reason_from_form(await request.form())
        except ReasonRequired as exc:
            return RedirectResponse(f"/pg/users?err={_q(str(exc))}", status_code=303)
        targets = await pg_user_targets(session, staff, pg_user_id=user_id)
        try:
            denied = await _guard_owned_mutation(staff, user_id, session=session)
            if denied is not None:
                return denied
            pg, _ = await _staff_pg(session, staff)
            await pg.set_disabled_by_id(user_id, True)
        except Exception as e:
            return RedirectResponse(f"/pg/users?err={_pg_err(e)}", status_code=303)
        await close_freezes_of_pg_user(session, user_id)
        await log_reasoned_action(
            session, staff, action="pg_user_disable", target_type="pg_user", target_id=user_id, reason=reason
        )
        await notify_customers(
            session, targets, action="pg_user_disable", reason=reason
        )
        return RedirectResponse(f"/pg/users?ok={_q('کاربر غیرفعال شد')}", status_code=303)

    @app.post("/pg/users/{user_id}/enable")
    async def pg_users_enable(
        request: Request,
        user_id: int,
        staff: dict = Depends(require_pg_perm("pg_users")),
        session: AsyncSession = Depends(get_db),
    ):
        if not staff_user_actions(staff)["enable"]:
            return RedirectResponse(f"/pg/users?err={_q('اجازه ندارید')}", status_code=303)
        try:
            reason = reason_from_form(await request.form())
        except ReasonRequired as exc:
            return RedirectResponse(f"/pg/users?err={_q(str(exc))}", status_code=303)
        targets = await pg_user_targets(session, staff, pg_user_id=user_id)
        try:
            denied = await _guard_owned_mutation(staff, user_id, session=session)
            if denied is not None:
                return denied
            if await held_pg_user_ids(session, [user_id]):
                return RedirectResponse(f"/pg/users?err={_q(STAFF_HELD_REFUSAL)}", status_code=303)
            pg, _ = await _staff_pg(session, staff)
            await switch_user_on(session, staff, pg=pg, pg_user_id=user_id)
        except Exception as e:
            return RedirectResponse(f"/pg/users?err={_pg_err(e)}", status_code=303)
        await log_reasoned_action(
            session, staff, action="pg_user_enable", target_type="pg_user", target_id=user_id, reason=reason
        )
        await notify_customers(
            session, targets, action="pg_user_enable", reason=reason
        )
        return RedirectResponse(f"/pg/users?ok={_q('کاربر فعال شد')}", status_code=303)

    @app.post("/pg/users/{user_id}/reset")
    async def pg_users_reset(
        request: Request,
        user_id: int,
        staff: dict = Depends(require_pg_perm("pg_users")),
        session: AsyncSession = Depends(get_db),
    ):
        acts = staff_user_actions(staff)
        if not acts["reset_usage"]:
            return RedirectResponse(f"/pg/users?err={_q('اجازه ندارید')}", status_code=303)
        try:
            reason = reason_from_form(await request.form())
        except ReasonRequired as exc:
            return RedirectResponse(f"/pg/users?err={_q(str(exc))}", status_code=303)
        targets = await pg_user_targets(session, staff, pg_user_id=user_id)
        try:
            denied = await _guard_owned_mutation(staff, user_id, session=session)
            if denied is not None:
                return denied
            pg, _ = await _staff_pg(session, staff)
            await reset_with_charge(session, staff, pg=pg, pg_user_id=user_id, now_ts=int(time.time()))
        except Exception as e:
            return RedirectResponse(f"/pg/users?err={_pg_err(e)}", status_code=303)
        await log_reasoned_action(
            session, staff, action="pg_user_reset_usage", target_type="pg_user", target_id=user_id, reason=reason
        )
        await notify_customers(
            session, targets, action="pg_user_reset_usage", reason=reason
        )
        return RedirectResponse(f"/pg/users?ok={_q('مصرف ریست شد')}", status_code=303)

    @app.post("/pg/users/{user_id}/revoke")
    async def pg_users_revoke(
        request: Request,
        user_id: int,
        staff: dict = Depends(require_pg_perm("pg_users")),
        session: AsyncSession = Depends(get_db),
    ):
        acts = staff_user_actions(staff)
        if not acts["revoke_sub"]:
            return RedirectResponse(f"/pg/users?err={_q('اجازه ندارید')}", status_code=303)
        try:
            reason = reason_from_form(await request.form())
        except ReasonRequired as exc:
            return RedirectResponse(f"/pg/users?err={_q(str(exc))}", status_code=303)
        targets = await pg_user_targets(session, staff, pg_user_id=user_id)
        try:
            denied = await _guard_owned_mutation(staff, user_id, session=session)
            if denied is not None:
                return denied
            pg, _ = await _staff_pg(session, staff)
            revoked = await pg.revoke_sub_by_id(user_id)
        except Exception as e:
            return RedirectResponse(f"/pg/users?err={_pg_err(e)}", status_code=303)
        await store_revoked_link(session, pg, pg_user_id=user_id, revoke_response=revoked, scope=staff_link_scope(staff))
        await log_reasoned_action(
            session, staff, action="pg_user_revoke_sub", target_type="pg_user", target_id=user_id, reason=reason
        )
        await notify_customers(
            session, targets, action="pg_user_revoke_sub", reason=reason
        )
        return RedirectResponse(f"/pg/users?ok={_q('لینک عوض شد؛ لینک قبلی دیگر کار نمی‌کند')}", status_code=303)

    @app.post("/pg/users/{user_id}/delete")
    async def pg_users_delete(
        request: Request,
        user_id: int,
        staff: dict = Depends(require_pg_perm("pg_users")),
        session: AsyncSession = Depends(get_db),
    ):
        if not staff_user_actions(staff)["delete"]:
            return RedirectResponse(f"/pg/users?err={_q('اجازه حذف ندارید')}", status_code=303)
        try:
            reason = reason_from_form(await request.form())
        except ReasonRequired as exc:
            return RedirectResponse(f"/pg/users?err={_q(str(exc))}", status_code=303)
        targets = await pg_user_targets(session, staff, pg_user_id=user_id)
        try:
            denied = await _guard_owned_mutation(staff, user_id, session=session)
            if denied is not None:
                return denied
            pg, _ = await _staff_pg(session, staff)
            from app.services.bot_user_admin import (
                detach_local_services_for_pg_user,
                ensure_pg_user_removed_or_absent,
            )

            # Idempotent: confirmed PG 404 still detaches local shop rows.
            await ensure_pg_user_removed_or_absent(
                pg, user_id, staff=staff, allow_disable_fallback=False
            )
            await detach_local_services_for_pg_user(session, user_id, commit=True)
        except Exception as e:
            return RedirectResponse(f"/pg/users?err={_pg_err(e)}", status_code=303)
        await log_reasoned_action(
            session, staff, action="pg_user_delete", target_type="pg_user", target_id=user_id, reason=reason
        )
        await notify_customers(
            session, targets, action="pg_user_delete", reason=reason
        )
        return RedirectResponse(f"/pg/users?ok={_q('کاربر حذف شد')}", status_code=303)
