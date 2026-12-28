"""Plans sold to resellers: create, edit, switch and delete."""

from __future__ import annotations

import logging

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.payg_plan_form import apply_payg_settings, payg_rate_and_settings
from app.api.pg_panel_access_pages import LOGIN_SHOWN_FIELD
from app.api.reseller_page_forms import _feature_perms_from_form, _q
from app.db.models import ResellerPlan
from app.services.pasarguard import get_pg
from app.services.pg_admin_subscription import set_plan_keeps_extras_from_form
from app.services.pg_quota import limit_snapshot_cards, load_staff_limit_snapshot
from app.services.package_children import ANY_NUMBER, set_package_children, set_package_children_from_form
from app.services.pg_role_capacity import ROLE_CAPACITY_HINT, ROLE_CAPACITY_HINT_PAYG, load_role_choices
from app.services.representative_role import role_from_form
from app.services.reseller_plan_capacity import validate_reseller_plan_capacity
from app.services.resellers import (
    PACK_PLAN_KINDS,
    DEFAULT_FEATURE_PERMS,
    FEATURE_PERMS,
    parse_perms,
    with_shop_settings,
)

logger = logging.getLogger(__name__)


def _parse_nonneg_int(form, key: str, default: int = 0) -> int:
    from app.services.numbers import parse_int

    try:
        return max(0, parse_int(str(form.get(key) or default), default=default))
    except ValueError:
        return default


def _parse_plan_kind(form) -> str:
    kind = str(form.get("plan_kind") or "subscription").strip().lower()
    if kind in {"subscription", "addon_volume", "addon_users"}:
        return kind
    return "subscription"


def _is_addon_plan_kind(kind: str | None) -> bool:
    return str(kind or "").strip().lower() in PACK_PLAN_KINDS


def _parse_renew_pricing_mode(form, *, allow_buy_extra: bool = False) -> str:
    """Parse renew mode; buy-extra subscriptions must use from_capacity."""
    if allow_buy_extra:
        return "from_capacity"
    mode = str(form.get("renew_pricing_mode") or "fixed").strip().lower()
    return mode if mode in {"fixed", "from_capacity"} else "fixed"


def _addon_fields_from_form(form, plan_kind: str) -> tuple[int, int]:
    """Validate pack size for addon plans. Raises ValueError on bad size."""
    addon_gb = _parse_nonneg_int(form, "addon_gb")
    addon_users = _parse_nonneg_int(form, "addon_users")
    if plan_kind == "addon_volume":
        if addon_gb <= 0:
            raise ValueError("حجم بسته باید بیشتر از صفر باشد")
        return addon_gb, 0
    if plan_kind == "addon_users":
        if addon_users <= 0:
            raise ValueError("تعداد کاربر بسته باید بیشتر از صفر باشد")
        return 0, addon_users
    return 0, 0


def _parse_pg_group_ids(form) -> str | None:
    ids: list[str] = []
    for k, v in form.items():
        key = str(k)
        if key.startswith("group_") and str(v).strip():
            ids.append(str(v).strip())
        elif key == "pg_group_ids" and str(v).strip():
            # comma-separated fallback
            ids.extend(x.strip() for x in str(v).split(",") if x.strip())
    # Preserve order, unique
    seen: list[str] = []
    for x in ids:
        if x not in seen:
            seen.append(x)
    return ",".join(seen) if seen else None


def register_reseller_plan_pages(app: FastAPI, *, render, require_admin, get_db) -> None:  # noqa: C901 - moved unchanged; simplifying it is separate work
    # ---- plans ----
    @app.get("/resellers/plans", response_class=HTMLResponse)
    async def reseller_plans_page(
        request: Request,
        staff: dict = Depends(require_admin),
    ):
        # Unified under /plans (audience=resellers section)
        return RedirectResponse("/plans#reseller-plans", status_code=303)

    @app.post("/resellers/plans")
    async def reseller_plan_create(
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        form = await request.form()
        from app.services.button_styles import parse_plan_button_style_form

        button_style = parse_plan_button_style_form(form)
        name = str(form.get("name") or "").strip()
        if not name:
            return RedirectResponse(f"/plans?err={_q('نام الزامی است')}#reseller-plans", status_code=303)
        try:
            price = int(str(form.get("price") or "0").replace(",", "").replace("٬", ""))
        except ValueError:
            price = 0
        plan_kind = _parse_plan_kind(form)
        try:
            sort_order = int(str(form.get("sort_order") or "0") or "0")
        except ValueError:
            sort_order = 0

        # Addon packs: capacity-only — no PG groups/role/perms/admin/share/extras.
        if _is_addon_plan_kind(plan_kind):
            try:
                addon_gb, addon_users = _addon_fields_from_form(form, plan_kind)
                await validate_reseller_plan_capacity(
                    staff, addon_gb=addon_gb, addon_users=addon_users, session=session
                )
            except ValueError as e:
                return RedirectResponse(
                    f"/plans?err={_q(str(e))}#reseller-plans", status_code=303
                )
            if max(0, price) <= 0:
                return RedirectResponse(
                    f"/plans?err={_q('قیمت بسته باید بیشتر از صفر باشد')}#reseller-plans",
                    status_code=303,
                )
            category_id = None
            try:
                from app.services.plan_categories import (
                    AUDIENCE_RESELLERS,
                    resolve_category_for_plan_write,
                )
                from app.services.shop_scope import ShopScopeError

                category_id = await resolve_category_for_plan_write(
                    session,
                    staff,
                    form.get("category_id"),
                    expected_audience=AUDIENCE_RESELLERS,
                )
            except (ShopScopeError, ValueError) as e:
                return RedirectResponse(
                    f"/plans?err={_q(str(e))}#reseller-plans-addons",
                    status_code=303,
                )
            plan = ResellerPlan(
                name=name,
                description=str(form.get("description") or "").strip() or None,
                price=max(0, price),
                billing_mode="fixed",
                price_per_gb=0,
                pg_group_ids=None,
                plan_kind=plan_kind,
                duration_days=0,
                included_gb=0,
                included_users=0,
                addon_gb=addon_gb,
                addon_users=addon_users,
                renew_pricing_mode="fixed",
                allow_buy_extra=False,
                extra_gb_price=0,
                extra_user_price=0,
                renew_price=0,
                can_approve_receipts=False,
                web_permissions="",
                bot_permissions="",
                create_pg_admin=False,
                create_web_access=False,
                share_pg_panel_url=False,
                pg_role_id=None,
                button_style=button_style,
                category_id=category_id,
                is_active=bool(form.get("is_active", "1")),
                sort_order=sort_order,
            )
            session.add(plan)
            await session.flush()
            from app.services.billing import sync_plan_billing_rate

            await sync_plan_billing_rate(session, plan)
            await session.commit()
            return RedirectResponse(
                f"/plans?ok={_q('بسته اضافه ذخیره شد')}#reseller-plans-addons",
                status_code=303,
            )

        billing_mode = str(form.get("billing_mode") or "fixed").strip().lower()
        if billing_mode not in {"fixed", "payg"}:
            billing_mode = "fixed"
        try:
            price_per_gb, payg_settings = payg_rate_and_settings(form, billing_mode=billing_mode)
        except ValueError as e:
            return RedirectResponse(f"/plans?err={_q(str(e))}#reseller-plans", status_code=303)
        pg_group_ids = _parse_pg_group_ids(form)
        if not pg_group_ids:
            return RedirectResponse(
                f"/plans?err={_q('حداقل یک گروه پاسارگارد الزامی است')}#reseller-plans",
                status_code=303,
            )
        perms = _feature_perms_from_form(form)
        try:
            await validate_reseller_plan_capacity(
                staff,
                included_gb=_parse_nonneg_int(form, "included_gb"),
                included_users=_parse_nonneg_int(form, "included_users"),
                session=session,
            )
        except ValueError as e:
            return RedirectResponse(
                f"/plans?err={_q(str(e))}#reseller-plans",
                status_code=303,
            )
        category_id = None
        try:
            from app.services.plan_categories import (
                AUDIENCE_RESELLERS,
                resolve_category_for_plan_write,
            )
            from app.services.shop_scope import ShopScopeError

            category_id = await resolve_category_for_plan_write(
                session,
                staff,
                form.get("category_id"),
                expected_audience=AUDIENCE_RESELLERS,
            )
        except (ShopScopeError, ValueError) as e:
            return RedirectResponse(
                f"/plans?err={_q(str(e))}#reseller-plans",
                status_code=303,
            )
        plan = ResellerPlan(
            name=name,
            description=str(form.get("description") or "").strip() or None,
            price=max(0, price),
            billing_mode=billing_mode,
            price_per_gb=price_per_gb,
            pg_group_ids=pg_group_ids,
            plan_kind="subscription",
            duration_days=_parse_nonneg_int(form, "duration_days"),
            included_gb=_parse_nonneg_int(form, "included_gb"),
            included_users=_parse_nonneg_int(form, "included_users"),
            addon_gb=0,
            addon_users=0,
            allow_buy_extra=bool(form.get("allow_buy_extra")) if billing_mode == "fixed" else False,
            extra_gb_price=_parse_nonneg_int(form, "extra_gb_price") if billing_mode == "fixed" else 0,
            extra_user_price=_parse_nonneg_int(form, "extra_user_price")
            if billing_mode == "fixed"
            else 0,
            renew_pricing_mode=_parse_renew_pricing_mode(
                form,
                allow_buy_extra=bool(form.get("allow_buy_extra")) if billing_mode == "fixed" else False,
            ),
            renew_price=_parse_nonneg_int(form, "renew_price"),
            carry_remaining_period=bool(form.get("carry_remaining_period")),
            carry_unused_volume=bool(form.get("carry_unused_volume")),
            charge_entry_on_upgrade=bool(form.get("charge_entry_on_upgrade")),
            can_approve_receipts="payments" in parse_perms(perms),
            web_permissions=perms,
            bot_permissions=perms,
            create_pg_admin=True,
            create_web_access=True,
            share_pg_panel_url=bool(form.get("share_pg_panel_url")),
            allow_pg_panel_access=bool(form.get("allow_pg_panel_access")),
            pg_login_allowed=bool(form.get("pg_login_allowed")),
            limit_to_groups=bool(form.get("limit_to_groups")),
            pg_role_id=role_from_form(form.get("pg_role_id"), None),
            button_style=button_style,
            category_id=category_id,
            is_active=bool(form.get("is_active", "1")),
            sort_order=sort_order,
        )
        set_plan_keeps_extras_from_form(plan, form)
        apply_payg_settings(plan, payg_settings)
        session.add(plan)
        await session.flush()
        from app.services.billing import sync_plan_billing_rate
        from app.services.reseller_plan_extra_packs import apply_extra_packs_from_form

        await sync_plan_billing_rate(session, plan)
        try:
            await set_package_children_from_form(session, plan, form)
            await apply_extra_packs_from_form(session, plan, form)
        except ValueError as e:
            await session.rollback()
            return RedirectResponse(
                f"/plans?err={_q(str(e))}#reseller-plans",
                status_code=303,
            )
        await session.commit()
        return RedirectResponse(f"/plans?ok={_q('پلن نمایندگی ذخیره شد')}#reseller-plans", status_code=303)

    @app.get("/resellers/plans/{plan_id}/edit", response_class=HTMLResponse)
    async def reseller_plan_edit_page(
        plan_id: int,
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        plan = await session.get(ResellerPlan, plan_id)
        if not plan:
            return RedirectResponse(f"/plans?err={_q('یافت نشد')}#reseller-plans", status_code=303)
        roles = await load_role_choices(get_pg())
        groups = []
        try:
            groups = await get_pg().get_groups_simple()
            if not isinstance(groups, list):
                groups = []
            groups = [g for g in groups if isinstance(g, dict)]
        except Exception:
            groups = []
        plan_group_ids = {
            x.strip()
            for x in (plan.pg_group_ids or "").split(",")
            if x.strip()
        }
        snap = await load_staff_limit_snapshot(staff, session=session)
        from app.services.button_styles import (
            CATEGORY_BUTTON_STYLE_OPTIONS,
            ITEM_BUTTON_STYLE_OPTIONS,
            PLAN_BUTTON_STYLE_OPTIONS,
        )
        from app.services.plan_categories import (
            AUDIENCE_RESELLERS,
            list_categories,
        )
        from app.services.plan_category_board import category_tones
        from app.services.reseller_plan_extra_packs import KIND_GB, KIND_USERS, list_packs
        from app.services.users import get_all_settings

        plan_categories = await list_categories(
            session, staff, audience=AUDIENCE_RESELLERS
        )
        gb_packs = await list_packs(session, int(plan.id), kind=KIND_GB, active_only=True)
        user_packs = await list_packs(session, int(plan.id), kind=KIND_USERS, active_only=True)

        return render(
            request,
            "reseller_plan_edit.html",
            {
                "staff": staff,
                "plan": plan,
                "feature_perms": FEATURE_PERMS,
                "selected_perms": with_shop_settings(
                    parse_perms(plan.web_permissions) or parse_perms(DEFAULT_FEATURE_PERMS)
                ),
                "pg_limit_snapshot": snap,
                "pg_limit_cards": limit_snapshot_cards(snap),
                "pg_roles": roles,
                "role_capacity_hint": ROLE_CAPACITY_HINT,
                "role_capacity_hint_payg": ROLE_CAPACITY_HINT_PAYG,
                "groups": groups,
                "pack_style_options": ITEM_BUTTON_STYLE_OPTIONS,
                "extra_gb_packs": [
                    {"amount": int(p.amount), "button_style": p.button_style} for p in gb_packs
                ],
                "extra_user_packs": [
                    {"amount": int(p.amount), "button_style": p.button_style} for p in user_packs
                ],
                "plan_group_ids": plan_group_ids,
                "plan_style_options": PLAN_BUTTON_STYLE_OPTIONS,
                "plan_categories": plan_categories,
                "reseller_category_tones": category_tones(
                    plan_categories, await get_all_settings(session), audience=AUDIENCE_RESELLERS
                ),
                "category_style_options": CATEGORY_BUTTON_STYLE_OPTIONS,
                "flash_ok": request.query_params.get("ok"),
                "flash_err": request.query_params.get("err"),
            },
        )

    @app.post("/resellers/plans/{plan_id}/edit")
    async def reseller_plan_edit_save(  # noqa: C901 - moved unchanged; simplifying it is separate work
        plan_id: int,
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        plan = await session.get(ResellerPlan, plan_id)
        if not plan:
            return RedirectResponse(f"/plans?err={_q('یافت نشد')}#reseller-plans", status_code=303)
        form = await request.form()
        from app.services.button_styles import parse_plan_button_style_form
        from app.services.pg_admin_subscription import is_current_capacity_plan

        button_style = parse_plan_button_style_form(form)

        # System «ظرفیت فعلی»: allow price/duration/perms/renew only — lock kind & capacity.
        if bool(getattr(plan, "is_system", False)) or is_current_capacity_plan(plan):
            plan.button_style = button_style
            plan.description = str(form.get("description") or "").strip() or None
            try:
                plan.price = max(
                    0, int(str(form.get("price") or "0").replace(",", "").replace("٬", ""))
                )
            except ValueError:
                pass
            try:
                plan.sort_order = int(str(form.get("sort_order") or "0") or "0")
            except ValueError:
                pass
            plan.plan_kind = "current_capacity"
            plan.is_system = True
            plan.is_active = True
            plan.billing_mode = "fixed"
            plan.price_per_gb = 0
            plan.pg_group_ids = None
            plan.included_gb = 0
            plan.included_users = 0
            plan.addon_gb = 0
            plan.addon_users = 0
            plan.create_pg_admin = False
            plan.create_web_access = True
            plan.duration_days = _parse_nonneg_int(form, "duration_days")
            plan.renew_price = _parse_nonneg_int(form, "renew_price")
            plan.allow_buy_extra = bool(form.get("allow_buy_extra"))
            plan.extra_gb_price = (
                _parse_nonneg_int(form, "extra_gb_price") if plan.allow_buy_extra else 0
            )
            plan.extra_user_price = (
                _parse_nonneg_int(form, "extra_user_price") if plan.allow_buy_extra else 0
            )
            plan.renew_pricing_mode = _parse_renew_pricing_mode(
                form, allow_buy_extra=bool(plan.allow_buy_extra)
            )
            plan.carry_remaining_period = bool(form.get("carry_remaining_period"))
            plan.carry_unused_volume = bool(form.get("carry_unused_volume"))
            plan.charge_entry_on_upgrade = bool(form.get("charge_entry_on_upgrade"))
            set_plan_keeps_extras_from_form(plan, form)
            plan.share_pg_panel_url = bool(form.get("share_pg_panel_url"))
            plan.allow_pg_panel_access = bool(form.get("allow_pg_panel_access"))
            if form.get(LOGIN_SHOWN_FIELD):
                plan.pg_login_allowed = bool(form.get("pg_login_allowed"))
            perms = _feature_perms_from_form(form)
            plan.web_permissions = perms
            plan.bot_permissions = perms
            plan.can_approve_receipts = "payments" in parse_perms(perms)
            # Keep name stable for operator recognition.
            from app.services.resellers import CURRENT_CAPACITY_PLAN_NAME

            plan.name = CURRENT_CAPACITY_PLAN_NAME
            from app.services.billing import sync_plan_billing_rate
            from app.services.reseller_plan_extra_packs import apply_extra_packs_from_form

            await sync_plan_billing_rate(session, plan)
            try:
                await set_package_children_from_form(session, plan, form)
                await apply_extra_packs_from_form(session, plan, form)
            except ValueError as e:
                await session.rollback()
                return RedirectResponse(
                    f"/resellers/plans/{plan_id}/edit?err={_q(str(e))}",
                    status_code=303,
                )
            await session.commit()
            return RedirectResponse(
                f"/plans?ok={_q('پلن ظرفیت فعلی ذخیره شد')}#reseller-plans",
                status_code=303,
            )

        name = str(form.get("name") or "").strip()
        if not name:
            return RedirectResponse(
                f"/resellers/plans/{plan_id}/edit?err={_q('نام الزامی است')}", status_code=303
            )
        plan.name = name
        plan.button_style = button_style
        plan.description = str(form.get("description") or "").strip() or None
        try:
            plan.price = max(0, int(str(form.get("price") or "0").replace(",", "").replace("٬", "")))
        except ValueError:
            pass
        try:
            plan.sort_order = int(str(form.get("sort_order") or "0") or "0")
        except ValueError:
            pass
        plan.is_active = bool(form.get("is_active"))
        plan_kind = _parse_plan_kind(form)

        if _is_addon_plan_kind(plan_kind):
            try:
                addon_gb, addon_users = _addon_fields_from_form(form, plan_kind)
                await validate_reseller_plan_capacity(
                    staff, addon_gb=addon_gb, addon_users=addon_users, session=session
                )
            except ValueError as e:
                return RedirectResponse(
                    f"/resellers/plans/{plan_id}/edit?err={_q(str(e))}", status_code=303
                )
            if int(plan.price or 0) <= 0:
                return RedirectResponse(
                    f"/resellers/plans/{plan_id}/edit?err={_q('قیمت بسته باید بیشتر از صفر باشد')}",
                    status_code=303,
                )
            try:
                from app.services.plan_categories import (
                    AUDIENCE_RESELLERS,
                    resolve_category_for_plan_write,
                )
                from app.services.shop_scope import ShopScopeError

                plan.category_id = await resolve_category_for_plan_write(
                    session,
                    staff,
                    form.get("category_id"),
                    expected_audience=AUDIENCE_RESELLERS,
                    allow_inactive_id=plan.category_id,
                )
            except (ShopScopeError, ValueError) as e:
                return RedirectResponse(
                    f"/resellers/plans/{plan_id}/edit?err={_q(str(e))}",
                    status_code=303,
                )
            # Strip subscription-only knobs — addons never provision admins/groups.
            plan.plan_kind = plan_kind
            plan.billing_mode = "fixed"
            plan.price_per_gb = 0
            plan.pg_group_ids = None
            plan.limit_to_groups = False
            await set_package_children(session, plan, allowed=False)
            plan.max_children = ANY_NUMBER
            plan.duration_days = 0
            plan.included_gb = 0
            plan.included_users = 0
            plan.addon_gb = addon_gb
            plan.addon_users = addon_users
            plan.renew_pricing_mode = "fixed"
            plan.allow_buy_extra = False
            plan.extra_gb_price = 0
            plan.extra_user_price = 0
            plan.renew_price = 0
            plan.can_approve_receipts = False
            plan.web_permissions = ""
            plan.bot_permissions = ""
            plan.create_pg_admin = False
            plan.create_web_access = False
            plan.share_pg_panel_url = False
            plan.pg_role_id = None
            from app.services.billing import sync_plan_billing_rate

            await sync_plan_billing_rate(session, plan)
            await session.commit()
            return RedirectResponse(
                f"/plans?ok={_q('بسته اضافه ذخیره شد')}#reseller-plans-addons",
                status_code=303,
            )

        billing_mode = str(form.get("billing_mode") or plan.billing_mode or "fixed").strip().lower()
        if billing_mode not in {"fixed", "payg"}:
            billing_mode = "fixed"
        plan.billing_mode = billing_mode
        pg_group_ids = _parse_pg_group_ids(form)
        if not pg_group_ids:
            return RedirectResponse(
                f"/resellers/plans/{plan_id}/edit?err={_q('حداقل یک گروه پاسارگارد الزامی است')}",
                status_code=303,
            )
        try:
            await validate_reseller_plan_capacity(
                staff,
                included_gb=_parse_nonneg_int(form, "included_gb"),
                included_users=_parse_nonneg_int(form, "included_users"),
                session=session,
            )
        except ValueError as e:
            return RedirectResponse(
                f"/resellers/plans/{plan_id}/edit?err={_q(str(e))}",
                status_code=303,
            )
        try:
            payg_rate, payg_settings = payg_rate_and_settings(form, billing_mode=billing_mode)
        except ValueError as e:
            return RedirectResponse(
                f"/resellers/plans/{plan_id}/edit?err={_q(str(e))}",
                status_code=303,
            )
        if billing_mode == "payg":
            plan.price_per_gb = payg_rate
            apply_payg_settings(plan, payg_settings)
            plan.pg_group_ids = pg_group_ids
            plan.allow_buy_extra = False
            plan.extra_gb_price = 0
            plan.extra_user_price = 0
        else:
            plan.price_per_gb = 0
            plan.pg_group_ids = pg_group_ids
            plan.allow_buy_extra = bool(form.get("allow_buy_extra"))
            plan.extra_gb_price = _parse_nonneg_int(form, "extra_gb_price")
            plan.extra_user_price = _parse_nonneg_int(form, "extra_user_price")
        perms = _feature_perms_from_form(form)
        plan.web_permissions = perms
        plan.bot_permissions = perms
        plan.can_approve_receipts = "payments" in parse_perms(perms)
        plan.share_pg_panel_url = bool(form.get("share_pg_panel_url"))
        plan.allow_pg_panel_access = bool(form.get("allow_pg_panel_access"))
        if form.get(LOGIN_SHOWN_FIELD):
            plan.pg_login_allowed = bool(form.get("pg_login_allowed"))
        if form.get("group_limit_shown"):
            plan.limit_to_groups = bool(form.get("limit_to_groups"))
        plan.renew_price = _parse_nonneg_int(form, "renew_price")
        plan.carry_remaining_period = bool(form.get("carry_remaining_period"))
        plan.carry_unused_volume = bool(form.get("carry_unused_volume"))
        plan.charge_entry_on_upgrade = bool(form.get("charge_entry_on_upgrade"))
        set_plan_keeps_extras_from_form(plan, form)
        plan.plan_kind = "subscription"
        plan.duration_days = _parse_nonneg_int(form, "duration_days")
        plan.included_gb = _parse_nonneg_int(form, "included_gb")
        plan.included_users = _parse_nonneg_int(form, "included_users")
        plan.addon_gb = 0
        plan.addon_users = 0
        plan.renew_pricing_mode = _parse_renew_pricing_mode(
            form, allow_buy_extra=bool(plan.allow_buy_extra)
        )
        plan.create_web_access = True
        plan.pg_role_id = role_from_form(form.get("pg_role_id"), plan.pg_role_id)
        try:
            from app.services.plan_categories import (
                AUDIENCE_RESELLERS,
                resolve_category_for_plan_write,
            )
            from app.services.shop_scope import ShopScopeError

            plan.category_id = await resolve_category_for_plan_write(
                session,
                staff,
                form.get("category_id"),
                expected_audience=AUDIENCE_RESELLERS,
                allow_inactive_id=plan.category_id,
            )
        except (ShopScopeError, ValueError) as e:
            return RedirectResponse(
                f"/resellers/plans/{plan_id}/edit?err={_q(str(e))}",
                status_code=303,
            )
        from app.services.billing import sync_plan_billing_rate
        from app.services.reseller_plan_extra_packs import apply_extra_packs_from_form

        await sync_plan_billing_rate(session, plan)
        try:
            await set_package_children_from_form(session, plan, form)
            await apply_extra_packs_from_form(session, plan, form)
        except ValueError as e:
            await session.rollback()
            return RedirectResponse(
                f"/resellers/plans/{plan_id}/edit?err={_q(str(e))}",
                status_code=303,
            )
        await session.commit()
        return RedirectResponse(
            f"/plans?ok={_q('پلن نمایندگی ذخیره شد')}#reseller-plans", status_code=303
        )

    @app.post("/resellers/plans/{plan_id}/toggle")
    async def reseller_plan_toggle(
        plan_id: int,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        plan = await session.get(ResellerPlan, plan_id)
        if plan:
            if bool(getattr(plan, "is_system", False)):
                return RedirectResponse(
                    f"/plans?err={_q('پلن سیستمی («ظرفیت فعلی») قابل خاموش‌کردن نیست')}#reseller-plans",
                    status_code=303,
                )
            plan.is_active = not plan.is_active
            from app.services.billing import sync_plan_billing_rate

            await sync_plan_billing_rate(session, plan)
            await session.commit()
        return RedirectResponse("/plans#reseller-plans", status_code=303)

    @app.post("/resellers/plans/{plan_id}/delete")
    async def reseller_plan_delete(
        plan_id: int,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.plans_catalog import PlanDeleteBlocked, delete_reseller_plan

        plan = await session.get(ResellerPlan, plan_id)
        if not plan:
            return RedirectResponse("/plans#reseller-plans", status_code=303)
        try:
            await delete_reseller_plan(session, plan)
            await session.commit()
        except PlanDeleteBlocked as e:
            try:
                await session.rollback()
            except Exception:
                logger.debug("reseller_plan_delete: ignored failure", exc_info=True)
            return RedirectResponse(
                f"/plans?err={_q(e.message)}#reseller-plans", status_code=303
            )
        return RedirectResponse(f"/plans?ok={_q('حذف شد')}#reseller-plans", status_code=303)
