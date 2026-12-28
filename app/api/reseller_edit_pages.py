"""One reseller: edit, colour tag, billing, subscription, role and removal."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.owner_package_pages import package_door
from app.api.pg_panel_access_pages import access_target_from_form
from app.api.reseller_page_forms import MINIAPP_STATUS_TEXT, _feature_perms_from_form, _q, _shop_miniapp_may_open
from app.api.shop_payg_price_pages import own_price_context
from app.db.models import BotUser, ResellerProfile, Role
from app.services.account_hold_guard import shop_hold_open
from app.services.bot_admins import WEB_ASSIGNABLE_ROLES, BotAdminRoleLocked, assert_role_change_allowed
from app.services.miniapp_shop import (
    shop_miniapp_state,
)
from app.services.payg_cap_state import is_cut_by_cap
from app.services.owner_telegram_link import needs_owner_link
from app.services.pasarguard import get_pg
from app.services.pg_connection_form import PgConnectionError, verify_admin_api_key
from app.services.person_tags import representative_tags
from app.services.platform_identity import is_explicit_owner_staff
from app.services.redact import operator_error
from app.services.representative_permissions import permission_groups_of
from app.services.representative_role_follow import follow_family_now
from app.services.representative_rights import children_switch_state, set_may_create_children
from app.services.reseller_bots import schedule_shop_menu_sync
from app.services.shop_panel_switches import apply_access_after_save, apply_access_before_save
from app.services.shop_closing import assert_may_close, handed_over_note, with_note
from app.services.reseller_capacity_view import allocation_view_for_shop
from app.services.resellers import (
    FEATURE_PERMS,
    notify_reseller_revoked,
    parse_perms,
    revoke_reseller,
)
from app.services.shop_credit import credit_overview
from app.services.shop_identity import relink_pg_admin
from app.services.shop_scope import ShopScopeError, assert_bot_user_in_scope
from app.services.volume_allocation import apply_oversell_switch

logger = logging.getLogger(__name__)


def _redirect_reseller_edit(user_id: int, *, ok: str | None = None, err: str | None = None):
    """Return to list and reopen edit modal."""
    qs = [f"edit={int(user_id)}"]
    if err:
        qs.append(f"err={_q(err)}")
    elif ok:
        qs.append(f"ok={_q(ok)}")
    return RedirectResponse(f"/resellers?{'&'.join(qs)}", status_code=303)


def _resync_menu_if_miniapp_changed(profile: ResellerProfile, was_open: bool) -> None:
    """The shop bot's «Open» button follows the permission and the shop's active state."""
    if _shop_miniapp_may_open(profile) != was_open:
        schedule_shop_menu_sync([int(profile.id)])


def register_reseller_edit_pages(app: FastAPI, *, staff_dep, render, require_admin, get_db) -> None:  # noqa: C901 - moved unchanged; simplifying it is separate work
    @app.get("/resellers/{user_id}/edit", response_class=HTMLResponse)
    async def reseller_edit_page(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        user = await session.get(BotUser, user_id)
        profile = (
            await session.execute(select(ResellerProfile).where(ResellerProfile.user_id == user_id))
        ).scalar_one_or_none()
        if not user or not profile:
            return RedirectResponse(f"/resellers?err={_q('نماینده یافت نشد')}", status_code=303)
        roles = []
        try:
            roles = await get_pg().get_admin_roles()
        except Exception:
            roles = []
        from app.services.authz import resolve_shop_permissions_from_profile

        perms = list(resolve_shop_permissions_from_profile(profile) or [])
        import secrets

        from app.services.billing import (
            is_payg,
            list_billing_transactions,
            usage_price_per_gb,
        )
        from app.services.formatting import format_toman

        billing_txs = []
        billing_rate = 0
        pg_limits = None
        min_unsuspend = 0
        wallet_balance = int(user.wallet_balance or 0)
        wallet_txs = []
        if is_payg(profile):
            from app.services.billing import ensure_payg_shop_wallet, list_billing_transactions
            from app.services.billing_suspend import restore_payg_reseller
            from app.services.bot_user_admin import list_wallet_txs

            was_linked = bool(getattr(profile, "payg_wallet_linked", False))
            _u, wallet_balance = await ensure_payg_shop_wallet(session, profile)
            await session.refresh(user)
            wallet_balance = int(user.wallet_balance or 0)
            # First-link only: lift legacy suspend caused by empty billing pot
            if (
                (not was_linked)
                and wallet_balance > 0
                and profile.billing_suspended_at is not None
            ):
                try:
                    await restore_payg_reseller(session, profile, commit=True)
                except Exception:
                    logging.getLogger(__name__).debug(
                        "edit auto-restore failed", exc_info=True
                    )
            else:
                await session.commit()
            billing_txs = await list_billing_transactions(session, int(user_id), limit=15)
            # PAYG billing pot is the platform purse (reseller_id IS NULL).
            wallet_txs = await list_wallet_txs(
                session, int(user_id), limit=15, shop_id=None
            )
            billing_rate = await usage_price_per_gb(session, profile)
            if profile.billing_suspended_at is not None and not is_cut_by_cap(profile):
                from app.services.billing_suspend import min_topup_to_unsuspend

                min_unsuspend = await min_topup_to_unsuspend(session)
        if profile.pg_admin_username:
            from app.services.pg_overview import build_reseller_pg_overview

            # Owner session + target reseller PG username — use platform client.
            staff_view = dict(staff)
            staff_view["pg_admin_username"] = profile.pg_admin_username
            staff_view["pg_role_id"] = profile.pg_role_id
            try:
                ov = await build_reseller_pg_overview(staff_view, session=session)
                if ov.get("ready"):
                    pg_limits = ov
            except Exception:
                pg_limits = None
        pg_subscription = None
        if profile.pg_admin_username:
            from app.db.models import ResellerPlan
            from app.services.formatting import format_expire_short
            from app.services.pg_admin_subscription import get_subscription, is_current_capacity_plan
            from app.services.representative_shares import shares_passed_on
            from app.services.reseller_capacity_view import build_capacity_view, live_capacity_from_overview

            sub = await get_subscription(session, profile.pg_admin_username)
            if sub is not None:
                plan = await session.get(ResellerPlan, int(sub.plan_id)) if sub.plan_id else None
                exp = sub.expires_at
                alloc = await allocation_view_for_shop(session, int(user_id))
                pg_subscription = {
                    "expires_at": format_expire_short(exp) if exp else None,
                    **build_capacity_view(
                        sub,
                        current_capacity=is_current_capacity_plan(plan),
                        live=live_capacity_from_overview(
                            pg_limits, await shares_passed_on(session, profile.pg_admin_username)
                        ),
                        allocation=alloc,
                    ),
                }
        from app.services.color_tags import color_tags_for_ui

        shop_held = await shop_hold_open(session, int(user_id))
        ctx = {
            "staff": staff,
            "user": user,
            "profile": profile,
            "person_tags": (
                await representative_tags(
                    session, staff, [(user, profile)], held={user.id} if shop_held else (), switched_off=()
                )
            )[int(user.id)],
            "feature_perms": FEATURE_PERMS,
            "selected_perms": perms,
            "miniapp_status": MINIAPP_STATUS_TEXT[await shop_miniapp_state(session, profile)],
            "pg_roles": roles,
            "is_payg": is_payg(profile),
            "billing_txs": billing_txs,
            "billing_rate": billing_rate,
            "package_door": await package_door(session, profile, staff),
            "can_see_payg_usage": is_payg(profile) and is_explicit_owner_staff(staff),
            "own_prices": await own_price_context(session, profile, staff),
            "wallet_balance": wallet_balance,
            "wallet_txs": wallet_txs,
            "pg_limits": pg_limits,
            "pg_subscription": pg_subscription,
            "shop_held": shop_held,
            "min_unsuspend": min_unsuspend,
            "format_toman": format_toman,
            "topup_nonce": secrets.token_hex(8),
            "flash_ok": request.query_params.get("ok"),
            "flash_err": request.query_params.get("err"),
            "color_tags": color_tags_for_ui(),
            "needs_owner_link": needs_owner_link(user),
            "pg_api_key_ready": False,
            "owner_can_toggle_oversell": is_explicit_owner_staff(staff),
            "perm_groups": permission_groups_of(profile),
            "children_switch": await children_switch_state(session, profile) if is_explicit_owner_staff(staff) else None,
            "credit": await credit_overview(session, int(user.id), balance=int(user.wallet_balance or 0))
            if is_payg(profile)
            else None,
        }
        if (getattr(profile, "pg_api_key_enc", None) or "").strip():
            ctx["pg_api_key_ready"] = True
        else:
            from app.services.org_principals import get_principal_by_reseller_profile

            linked = await get_principal_by_reseller_profile(session, int(profile.id))
            if linked is not None and (getattr(linked, "pg_api_key_enc", None) or "").strip():
                ctx["pg_api_key_ready"] = True
        if request.query_params.get("fragment") == "1":
            return render(request, "_reseller_edit_body.html", ctx)
        return render(request, "reseller_edit.html", ctx)

    async def _load_scoped_reseller(
        session: AsyncSession, staff: dict, user_id: int
    ):
        from app.services.platform_identity import is_explicit_owner_staff
        from app.services.representative_unification import descendant_shop_profile_ids

        user = await session.get(BotUser, int(user_id))
        profile = (
            await session.execute(
                select(ResellerProfile).where(ResellerProfile.user_id == int(user_id))
            )
        ).scalar_one_or_none()
        if not user or not profile:
            return None, None, "missing"
        if not is_explicit_owner_staff(staff):
            allowed = await descendant_shop_profile_ids(session, staff)
            if int(profile.id) not in allowed:
                return None, None, "forbidden"
        return user, profile, "ok"

    @app.get("/resellers/{user_id}/color-tag", response_class=HTMLResponse)
    async def reseller_color_tag_page(
        user_id: int,
        request: Request,
        staff: dict = Depends(staff_dep),
        session: AsyncSession = Depends(get_db),
    ):
        from fastapi import HTTPException

        from app.services.color_tags import color_tags_for_ui
        from app.services.representative_unification import (
            RepresentativeUnifyError,
            assert_live_parent_for_child,
        )

        # Same live-parent gate as GET /resellers (no weaker color-tag bypass).
        try:
            await assert_live_parent_for_child(session, staff)
        except RepresentativeUnifyError:
            raise HTTPException(status_code=403, detail="forbidden") from None

        user, _profile, status = await _load_scoped_reseller(session, staff, user_id)
        if status == "forbidden":
            raise HTTPException(status_code=403, detail="forbidden")
        if status != "ok" or user is None:
            return RedirectResponse(f"/resellers?err={_q('نماینده یافت نشد')}", status_code=303)
        ctx = {
            "staff": staff,
            "user": user,
            "color_tags": color_tags_for_ui(),
            "flash_ok": request.query_params.get("ok"),
            "flash_err": request.query_params.get("err"),
        }
        if request.query_params.get("fragment") == "1":
            return render(request, "_reseller_color_tag_body.html", ctx)
        return render(request, "_reseller_color_tag_body.html", ctx)

    @app.post("/resellers/{user_id}/color-tag")
    async def reseller_color_tag_save(
        user_id: int,
        request: Request,
        staff: dict = Depends(staff_dep),
        session: AsyncSession = Depends(get_db),
    ):
        """Set color tag on a reseller BotUser within actor scope."""
        from fastapi import HTTPException

        from app.services.color_tags import apply_color_tag
        from app.services.platform_identity import is_explicit_owner_staff
        from app.services.representative_unification import (
            RepresentativeUnifyError,
            assert_live_parent_for_child,
        )

        # Same live-parent gate as GET /resellers (no weaker color-tag bypass).
        try:
            await assert_live_parent_for_child(session, staff)
        except RepresentativeUnifyError:
            raise HTTPException(status_code=403, detail="forbidden") from None

        form = await request.form()
        user, _profile, status = await _load_scoped_reseller(session, staff, user_id)
        if status == "forbidden":
            return RedirectResponse("/home", status_code=303)
        if status != "ok" or user is None:
            return RedirectResponse(f"/resellers?err={_q('نماینده یافت نشد')}", status_code=303)
        apply_color_tag(user, str(form.get("color_tag") or ""))
        await session.commit()
        referer = str(request.headers.get("referer") or "")
        if is_explicit_owner_staff(staff) and "/edit" in referer:
            return _redirect_reseller_edit(user_id, ok="تگ ریسک ذخیره شد")
        return RedirectResponse(
            f"/resellers?ok={_q('تگ ریسک ذخیره شد')}",
            status_code=303,
        )
    @app.post("/resellers/{user_id}/edit")
    async def reseller_edit_save(  # noqa: C901 - moved unchanged; simplifying it is separate work
        user_id: int,
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        form = await request.form()
        user = await session.get(BotUser, user_id)
        profile = (
            await session.execute(select(ResellerProfile).where(ResellerProfile.user_id == user_id))
        ).scalar_one_or_none()
        if not user or not profile:
            return RedirectResponse(f"/resellers?err={_q('نماینده یافت نشد')}", status_code=303)
        clear_api_key = str(form.get("clear_pg_api_key") or "").strip().lower() in {"1", "on", "true", "yes"}
        new_api_key = ""
        if not clear_api_key:
            target_admin = str(form.get("pg_admin_username") or "").strip() or profile.pg_admin_username
            # The panel is asked before anything of the form is applied, outside a transaction.
            await session.commit()
            try:
                new_api_key = await verify_admin_api_key(str(form.get("pg_api_key") or ""), target_admin)
            except PgConnectionError as e:
                return _redirect_reseller_edit(user_id, err=str(e))
        perms = _feature_perms_from_form(form)
        miniapp_before = _shop_miniapp_may_open(profile)
        was_active = bool(profile.is_active)
        profile.web_permissions = perms
        profile.bot_permissions = perms  # must stay identical
        profile.can_approve_receipts = "payments" in parse_perms(perms)
        # An owner's hold keeps the shop off until it is released from its own action.
        profile.is_active = bool(form.get("is_active")) and not await shop_hold_open(session, int(profile.user_id))
        pg_access_target = access_target_from_form(form, profile)
        apply_access_before_save(
            profile,
            target=pg_access_target,
            share_panel_url=bool(form.get("share_pg_panel_url")),
        )
        # An unchecked switch is not posted; the marker says the switch was on the form.
        apply_oversell_switch(
            profile,
            shown=bool(form.get("volume_oversell_shown")),
            allow=bool(form.get("allow_volume_oversell")),
            actor_is_owner=is_explicit_owner_staff(staff),
        )
        pg_role_raw = str(form.get("pg_role_id") or "").strip()
        new_pg_role_id = int(pg_role_raw) if pg_role_raw.isdigit() else None
        profile.pg_role_id = new_pg_role_id
        try:
            await relink_pg_admin(
                session,
                profile,
                str(form.get("pg_admin_username") or ""),
                has_new_credentials=bool(
                    str(form.get("web_password") or "").strip() or str(form.get("pg_api_key") or "").strip()
                ),
            )
        except ValueError as e:
            return _redirect_reseller_edit(user_id, err=str(e))
        # Push role to PasarGuard so edit is not local-only (limited roles depend on live role).
        if profile.pg_admin_username and new_pg_role_id is not None:
            from app.services.pasarguard import PasarGuardError, get_pg

            try:
                await get_pg().modify_admin(
                    profile.pg_admin_username,
                    {"role_id": int(new_pg_role_id)},
                )
            except PasarGuardError as e:
                return _redirect_reseller_edit(user_id, err=e.user_message(fallback=str(e)))
            except Exception as e:
                logger.warning("PasarGuard admin role sync failed", exc_info=True)
                return _redirect_reseller_edit(
                    user_id, err=operator_error(e, prefix="همگام‌سازی نقش پاسارگارد ناموفق")
                )
        from app.services.reseller_access import normalize_telegram_ids_csv

        profile.bot_admin_ids = normalize_telegram_ids_csv(
            str(form.get("bot_admin_ids") or "").strip() or None
        )
        new_pass = str(form.get("web_password") or "").strip()
        if new_pass:
            from app.services.resellers import apply_reseller_panel_password
            from app.services.web_auth import validate_password_strength

            ok, perr = validate_password_strength(new_pass)
            if not ok:
                return _redirect_reseller_edit(user_id, err=perr)
            try:
                await apply_reseller_panel_password(session, profile, new_pass, sync_pg=True)
            except ValueError as e:
                return _redirect_reseller_edit(user_id, err=str(e))
            if profile.web_username and not profile.setup_completed_at:
                profile.setup_completed_at = datetime.now(timezone.utc)
        if clear_api_key or new_api_key:
            from app.services.resellers import apply_reseller_pg_api_key

            try:
                await apply_reseller_pg_api_key(
                    session,
                    profile,
                    api_key=new_api_key if not clear_api_key else None,
                    clear=clear_api_key,
                )
            except ValueError as e:
                return _redirect_reseller_edit(user_id, err=str(e))
        mode = str(form.get("billing_mode") or "").strip().lower()
        if mode in {"fixed", "payg"}:
            from app.services.billing_mode import switch_billing_mode

            try:
                await switch_billing_mode(
                    session,
                    profile,
                    mode,
                    confirmed=bool(form.get("confirm_billing_mode_change")),
                )
            except ValueError as e:
                return _redirect_reseller_edit(user_id, err=str(e))
        user.role = Role.RESELLER.value if profile.is_active else Role.USER.value
        await session.commit()
        if was_active != bool(profile.is_active):
            from app.services.reseller_bots import sync_reseller_bot_runtime

            await sync_reseller_bot_runtime(profile)
        _resync_menu_if_miniapp_changed(profile, miniapp_before)
        if new_pg_role_id is not None:
            await follow_family_now(session, get_pg(), profile.pg_admin_username)
        if form.get("children_switch_shown") and await children_switch_state(session, profile) is not None:
            await set_may_create_children(
                session, int(profile.id), allow=bool(form.get("can_create_children")),
                actor_is_owner=is_explicit_owner_staff(staff),
            )
        access_warning = await apply_access_after_save(session, profile, target=pg_access_target)
        if access_warning:
            return _redirect_reseller_edit(user_id, err=access_warning)
        return _redirect_reseller_edit(user_id, ok='ذخیره شد')

    @app.post("/resellers/{user_id}/billing-topup")
    async def reseller_billing_topup(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        """Manual increase or decrease of a reseller wallet (PAYG or fixed), Super Admin only."""
        from app.services.bot_user_admin import parse_admin_wallet_amount, parse_admin_wallet_mode
        from app.services.reseller_wallet import adjust_reseller_wallet, schedule_followups

        user = await session.get(BotUser, user_id)
        if user is None or await session.scalar(
            select(ResellerProfile.id).where(ResellerProfile.user_id == user_id)
        ) is None:
            return RedirectResponse(f"/resellers?err={_q('نماینده یافت نشد')}", status_code=303)
        form = await request.form()
        note = str(form.get("note") or "").strip()
        try:
            amount = parse_admin_wallet_amount(str(form.get("amount") or "").replace(",", ""))
            # Forms from before the decrease button carry no mode: they were always a charge.
            mode = parse_admin_wallet_mode(str(form.get("mode") or "credit"))
        except ValueError as e:
            return _redirect_reseller_edit(user_id, err=str(e))
        nonce = str(form.get("nonce") or "").strip()
        if len(nonce) < 8:
            return _redirect_reseller_edit(user_id, err='فرم شارژ منقضی شده — صفحه را تازه کنید')
        actor = str(staff.get("username") or staff.get("role") or "admin")
        # The charge key keeps its earlier format so a form opened before the update stays a no-op.
        key = (
            f"manual:{user_id}:{amount}:{note}:{actor}:{nonce}"
            if mode == "credit"
            else f"manual-debit:{user_id}:{amount}:{note}:{actor}:{nonce}"
        )
        try:
            change = await adjust_reseller_wallet(
                session, user, amount, mode=mode, actor=actor, note=note, idempotency_key=key
            )
        except ValueError as e:
            return _redirect_reseller_edit(user_id, err=str(e))
        schedule_followups(change)
        if mode == "credit":
            return _redirect_reseller_edit(user_id, ok=f'شارژ کیف پول به مبلغ {amount:,} تومان ثبت شد')
        return _redirect_reseller_edit(user_id, ok=f'از کیف پول {amount:,} تومان کسر شد')

    @app.post("/resellers/{user_id}/subscription/adjust")
    async def reseller_subscription_adjust(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        user = await session.get(BotUser, user_id)
        profile = (
            await session.execute(select(ResellerProfile).where(ResellerProfile.user_id == user_id))
        ).scalar_one_or_none()
        if not user or not profile:
            return RedirectResponse(f"/resellers?err={_q('نماینده یافت نشد')}", status_code=303)
        form = await request.form()
        days_raw = str(form.get("extra_days") or "0").strip() or "0"
        gb_raw = str(form.get("extra_gb") or "0").strip() or "0"
        try:
            from app.services.numbers import parse_int

            extra_days = parse_int(days_raw)
            extra_gb = parse_int(gb_raw)
        except ValueError:
            return _redirect_reseller_edit(user_id, err="مقادیر تغییر ظرفیت نامعتبر است")
        from app.services.adjust_mode import signed_adjustment
        from app.services.reseller_capacity import admin_adjust_reseller_subscription

        try:
            extra_days, extra_gb_signed = signed_adjustment(
                str(form.get("mode") or "").strip() or None, days=extra_days, gb=extra_gb
            )
            extra_gb = int(extra_gb_signed)
        except ValueError as e:
            return _redirect_reseller_edit(user_id, err=str(e))

        try:
            await admin_adjust_reseller_subscription(
                session, profile, extra_days=extra_days, extra_gb=extra_gb
            )
        except ValueError as e:
            return _redirect_reseller_edit(user_id, err=str(e))
        except Exception as e:
            logger.warning("Reseller capacity adjustment failed", exc_info=True)
            return _redirect_reseller_edit(user_id, err=operator_error(e, prefix="تغییر ظرفیت ناموفق"))
        return _redirect_reseller_edit(user_id, ok="ظرفیت اشتراک به‌روز شد")

    @app.post("/resellers/{user_id}/subscription/sync")
    async def reseller_subscription_sync(
        user_id: int,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.platform_identity import is_explicit_owner_staff
        from app.services.reseller_capacity_view import sync_reseller_capacity

        if not is_explicit_owner_staff(staff):
            return _redirect_reseller_edit(user_id, err="فقط مالک اصلی می‌تواند ظرفیت را از پاسارگارد همگام کند")
        profile = (
            await session.execute(select(ResellerProfile).where(ResellerProfile.user_id == user_id))
        ).scalar_one_or_none()
        if not profile:
            return RedirectResponse(f"/resellers?err={_q('نماینده یافت نشد')}", status_code=303)
        try:
            gb, users = await sync_reseller_capacity(session, profile)
        except ValueError as e:
            return _redirect_reseller_edit(user_id, err=str(e))
        gb_text = f"{gb} گیگ" if gb else "حجم نامحدود"
        users_text = f"{users} کاربر" if users else "کاربر نامحدود"
        return _redirect_reseller_edit(user_id, ok=f"ظرفیت از پاسارگارد خوانده شد: {gb_text} · {users_text}")

    @app.post("/resellers/{user_id}/delete")
    async def reseller_delete(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        form = await request.form()
        from app.services.delete_reason import delete_reason_too_short, extract_delete_reason

        reason = extract_delete_reason(form)
        if delete_reason_too_short(reason):
            return RedirectResponse(
                f"/resellers?err={_q('علت حذف نمایندگی الزامی است (حداقل ۳ کاراکتر)')}",
                status_code=303,
            )
        try:
            info = await revoke_reseller(
                session, user_id, delete_pg_admin=True, reason=reason
            )
        except ValueError as e:
            return RedirectResponse(f"/resellers?err={_q(str(e))}", status_code=303)
        except Exception as e:
            from app.services.users import friendly_user_delete_error

            return RedirectResponse(
                f"/resellers?err={_q(friendly_user_delete_error(e))}", status_code=303
            )
        from app.services.notifications import actor_label_from_staff

        user = await session.get(BotUser, user_id)
        notified = False
        moved = with_note("", handed_over_note(info))
        if user:
            notified = await notify_reseller_revoked(
                int(info["telegram_id"]),
                reason,
                session=session,
                user=user,
                actor=actor_label_from_staff(staff),
            )
        else:
            notified = await notify_reseller_revoked(int(info["telegram_id"]), reason)
        label = info.get("telegram_id") or user_id
        note = " — پیام علت ارسال شد" if notified else " — پیام تلگرام ارسال نشد"
        pg_note = ""
        if info.get("pg_admin_username"):
            if info.get("pg_admin_deleted"):
                pg_note = f" — ادمین پاسارگارد «{info['pg_admin_username']}» هم حذف شد"
            else:
                pg_note = (
                    f" — ادمین پاسارگارد «{info['pg_admin_username']}» حذف نشد "
                    "(ممکن است از قبل نبوده باشد)"
                )
        return RedirectResponse(
            f"/resellers?ok={_q(f'نمایندگی {label} حذف شد{moved}{note}{pg_note}')}",
            status_code=303,
        )

    @app.post("/resellers/{user_id}/role")
    async def reseller_set_role(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        form = await request.form()
        role = str(form.get("role") or "").strip()
        user = await session.get(BotUser, user_id)
        profile = (
            await session.execute(select(ResellerProfile).where(ResellerProfile.user_id == user_id))
        ).scalar_one_or_none()
        if not user or not profile:
            return RedirectResponse(f"/resellers?err={_q('نماینده یافت نشد')}", status_code=303)
        try:
            assert_role_change_allowed(user, role)
        except BotAdminRoleLocked as exc:
            return RedirectResponse(f"/resellers?err={_q(str(exc))}", status_code=303)
        if role not in WEB_ASSIGNABLE_ROLES:
            return RedirectResponse(f"/resellers?err={_q('نقش نامعتبر')}", status_code=303)

        reason = str(form.get("reason") or "").strip()
        # Reason is optional for role demotion; required only on explicit delete endpoints.

        if role == Role.USER.value:
            try:
                info = await revoke_reseller(
                    session, user_id, delete_pg_admin=True, reason=reason
                )
            except ValueError as e:
                return RedirectResponse(f"/resellers?err={_q(str(e))}", status_code=303)
            except Exception as e:
                from app.services.users import friendly_user_delete_error

                return RedirectResponse(
                    f"/resellers?err={_q(friendly_user_delete_error(e))}", status_code=303
                )
            from app.services.notifications import actor_label_from_staff

            user = await session.get(BotUser, user_id)
            if user:
                await notify_reseller_revoked(
                    int(info["telegram_id"]),
                    reason,
                    session=session,
                    user=user,
                    actor=actor_label_from_staff(staff),
                )
            else:
                await notify_reseller_revoked(int(info["telegram_id"]), reason)
            done = with_note("نقش به کاربر عادی تغییر کرد و اطلاع داده شد", handed_over_note(info))
            return RedirectResponse(
                f"/resellers?ok={_q(done)}",
                status_code=303,
            )

        # reseller
        from app.services.notifications import actor_label_from_staff, notify_account_edit

        old_role = user.role
        profile.is_active = True
        user.role = Role.RESELLER.value
        await session.commit()
        from app.services.reseller_bots import sync_reseller_bot_runtime

        await sync_reseller_bot_runtime(profile)
        await notify_account_edit(
            session,
            user=user,
            event="role",
            reason=reason,
            old_role=old_role,
            new_role=Role.RESELLER.value,
            actor=actor_label_from_staff(staff),
        )
        return RedirectResponse(
            f"/resellers?edit={int(user_id)}&ok={_q('نقش نماینده فعال شد')}",
            status_code=303,
        )

    @app.post("/resellers/{user_id}/delete-user")
    async def reseller_delete_user(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        """Full bot-user delete from resellers tab (same cascade as /users delete)."""
        form = await request.form()
        from app.services.delete_reason import delete_reason_too_short, extract_delete_reason

        reason = extract_delete_reason(form)
        if delete_reason_too_short(reason):
            return RedirectResponse(
                f"/resellers?err={_q('علت حذف کاربر الزامی است')}",
                status_code=303,
            )
        from app.services.notifications import actor_label_from_staff, notify_account_edit
        from app.services.users import delete_bot_user, friendly_user_delete_error

        # Notify before delete while telegram_id still available
        user = await session.get(BotUser, user_id)
        if not user:
            return RedirectResponse(f"/resellers?err={_q('کاربر یافت نشد')}", status_code=303)
        try:
            assert_bot_user_in_scope(staff, user)
        except ShopScopeError as e:
            return RedirectResponse(f"/resellers?err={_q(e.message)}", status_code=303)
        try:
            await assert_may_close(session, user_id)
            await notify_account_edit(
                session,
                user=user,
                event="user_delete",
                reason=reason,
                actor=actor_label_from_staff(staff),
            )
            info = await delete_bot_user(
                session,
                user_id,
                actor_user_id=staff.get("bot_user_id"),
            )
        except ValueError as e:
            return RedirectResponse(f"/resellers?err={_q(str(e))}", status_code=303)
        except Exception as e:
            return RedirectResponse(
                f"/resellers?err={_q(friendly_user_delete_error(e))}", status_code=303
            )
        label = info.get("name") or info.get("telegram_id")
        done = with_note(f"کاربر {label} کامل حذف شد", handed_over_note(info))
        return RedirectResponse(
            f"/resellers?ok={_q(done)}",
            status_code=303,
        )
