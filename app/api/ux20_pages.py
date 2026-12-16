"""UX20 web routes: delivery queue, gift codes, export/import, notes, magic links."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from urllib.parse import quote

from fastapi import Depends, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, ChargeCode, Order
from app.services.authz import authz_from_staff, can_shop
from app.services.customer_marks import has_customer_notes_permission, save_marks
from app.services.db_safe import rollback_quiet
from app.services.gift_codes import delete_gift_code, gift_code_scope, parse_expiry_days
from app.services.staff_audit import actor_from_staff, add_staff_action
from app.services.shop_scope import is_platform_admin, shop_owner_id, ShopScopeError, assert_order_retry_in_scope
from app.services.users import set_setting
from app.services.charge_codes import create_charge_code
from app.services.delivery_failures import retry_delivery
from app.services.shop_bundle import export_shop_bundle, import_shop_bundle, shop_bundle_to_json

logger = logging.getLogger(__name__)
# A settings + plans export is a few hundred kilobytes at most.
MAX_SHOP_BUNDLE_BYTES = 5 * 1024 * 1024


def _gift_rules(form, *, current_expiry: datetime | None = None) -> dict:
    def number(name, default=None):
        raw = str(form.get(name) or "").strip().replace(",", "").replace("٬", "")
        try:
            return int(raw) if raw else default
        except ValueError as exc:
            raise ValueError("مبلغ، درصد و تعداد استفاده باید عدد صحیح باشند") from exc

    return dict(
        kind=str(form.get("kind") or "wallet"), amount=number("amount", 0),
        percent=number("percent", 0), max_discount_toman=number("max_discount_toman"),
        max_uses=number("max_uses", 1 if "max_uses" not in form else None),
        max_uses_per_user=number("max_uses_per_user"),
        expires_at=parse_expiry_days(
            str(form.get("expires_in_days") or ""),
            current=current_expiry,
            shown=str(form.get("expires_in_days_shown") or ""),
        ),
        first_purchase_only=str(form.get("first_purchase_only") or "") in {"1", "on", "true"},
        purchase_types=form.getlist("purchase_types"),
        plan_ids=form.getlist("plan_ids"),
    )


def register_ux20_pages(app, *, render, require_staff, require_admin, get_db):
    @app.post("/plans/{plan_id}/clone")
    async def plans_clone(
        plan_id: int,
        request: Request,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        authz = authz_from_staff(staff)
        if not (is_platform_admin(staff) or can_shop(authz, "plans")):
            return RedirectResponse("/home", status_code=303)
        from app.services.plan_clone import clone_plan

        rid = None if is_platform_admin(staff) else shop_owner_id(staff)
        try:
            copy = await clone_plan(session, plan_id, owner_reseller_id=rid)
            return RedirectResponse(
                f"/plans/{copy.id}/edit?ok={quote('کپی پلن ساخته شد — فعلاً خاموش است')}",
                status_code=303,
            )
        except Exception as exc:
            from app.services.redact import user_safe_error

            return RedirectResponse(
                f"/plans?err={quote(user_safe_error(exc, fallback='خطا در کپی پلن'))}",
                status_code=303,
            )

    @app.post("/orders/{order_id}/retry-delivery")
    async def orders_retry_delivery(
        order_id: int,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        authz = authz_from_staff(staff)
        if not (is_platform_admin(staff) or can_shop(authz, "orders")):
            return RedirectResponse("/home", status_code=303)
        order = (
            await session.execute(select(Order).where(Order.id == int(order_id)))
        ).scalar_one_or_none()
        if not order:
            return RedirectResponse(
                f"/finance?tab=delivery&err={quote('سفارش پیدا نشد')}", status_code=303
            )
        try:
            assert_order_retry_in_scope(staff, order)
        except ShopScopeError as e:
            return RedirectResponse(
                f"/finance?tab=delivery&err={quote(e.message)}", status_code=303
            )
        try:
            from app.db.models import Payment
            from app.services.payment_review_diag import diagnose_order_delivery

            pay = (
                await session.execute(
                    select(Payment)
                    .where(Payment.order_id == int(order_id))
                    .order_by(Payment.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            diag = await diagnose_order_delivery(session, order, payment=pay)
            await retry_delivery(session, int(order_id))
            ok_msg = (
                "پیام تحویل دوباره ارسال شد"
                if diag.preferred_action == "resend"
                else "تحویل ادامه یافت"
            )
            return RedirectResponse(
                f"/finance?tab=delivery&ok={quote(ok_msg)}",
                status_code=303,
            )
        except Exception as exc:
            from app.services.redact import user_safe_error

            return RedirectResponse(
                f"/finance?tab=delivery&err={quote(user_safe_error(exc, fallback='تلاش مجدد ناموفق'))}",
                status_code=303,
            )

    @app.post("/users/{user_id}/staff-note")
    async def users_staff_note(
        user_id: int,
        note: str = Form(""),
        risk_manual: str = Form(""),
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.user_risk import parse_risk_flags, refresh_user_risk, serialize_risk_flags

        if not has_customer_notes_permission(staff):
            return RedirectResponse("/home", status_code=303)
        user = (
            await session.execute(select(BotUser).where(BotUser.id == int(user_id)))
        ).scalar_one_or_none()
        if not user:
            return RedirectResponse("/users", status_code=303)
        try:
            await save_marks(session, staff=staff, user=user, note=note or "")
        except PermissionError:
            return RedirectResponse("/home", status_code=303)
        # Manual risk checkbox removed — staff risk level lives on color_tag.
        # Keep automatic risk_flags refresh; strip stale "manual" markers.
        flags = [f for f in parse_risk_flags(user.risk_flags) if f != "manual"]
        user.risk_flags = serialize_risk_flags(flags)
        await refresh_user_risk(session, user)
        await session.commit()
        # Users UI is list + edit modal — there is no GET /users/{id}
        from app.api.user_pages import _redirect_user

        return _redirect_user(user_id, ok="یادداشت ذخیره شد")

    @app.post("/users/{user_id}/color-tag")
    async def users_color_tag(
        user_id: int,
        color_tag: str = Form(""),
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        if not has_customer_notes_permission(staff):
            return RedirectResponse("/home", status_code=303)
        user = (
            await session.execute(select(BotUser).where(BotUser.id == int(user_id)))
        ).scalar_one_or_none()
        if not user:
            return RedirectResponse("/users", status_code=303)
        try:
            await save_marks(session, staff=staff, user=user, tag=color_tag)
        except PermissionError:
            return RedirectResponse("/home", status_code=303)
        await session.commit()
        from app.api.user_pages import _redirect_user

        return _redirect_user(user_id, ok="تگ ریسک ذخیره شد")

    @app.post("/plans/gift-codes")
    async def gift_codes_create(
        request: Request,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        try:
            rid = gift_code_scope(staff)
        except PermissionError:
            return RedirectResponse("/home", status_code=303)
        try:
            form = await request.form()
            row = await create_charge_code(
                session, reseller_id=rid, note=str(form.get("note") or ""),
                code=str(form.get("code") or "") or None,
                audit=actor_from_staff(staff, shop_id=rid), **_gift_rules(form),
            )
            return RedirectResponse(
                f"/gift-codes?ok={quote('کد ساخته شد: ' + row.code)}",
                status_code=303,
            )
        except Exception as exc:
            from app.services.redact import user_safe_error

            await session.rollback()
            return RedirectResponse(
                f"/gift-codes?err={quote(user_safe_error(exc, fallback='خطا'))}",
                status_code=303,
            )

    @app.post("/plans/gift-codes/{code_id}/edit")
    async def gift_codes_edit(
        code_id: int, request: Request,
        staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db),
    ):
        from app.services.gift_codes import check_code_plans, validate_rules

        try:
            rid = gift_code_scope(staff)
        except PermissionError:
            return RedirectResponse("/home", status_code=303)
        try:
            # Serialize edits with usage claims; never reset the usage history.
            row = (await session.execute(select(ChargeCode).where(
                ChargeCode.id == code_id,
                ChargeCode.reseller_id == rid if rid else ChargeCode.reseller_id.is_(None),
            ).with_for_update())).scalar_one_or_none()
            if not row:
                return RedirectResponse("/gift-codes", status_code=303)
            form = await request.form()
            rules = validate_rules(**_gift_rules(form, current_expiry=row.expires_at))
            if rules["kind"] != row.kind:
                raise ValueError("نوع کد پس از ساخت قابل تغییر نیست؛ یک کد جدید بسازید")
            await check_code_plans(session, rules["plan_ids"], shop_id=rid)
            for name, value in rules.items():
                setattr(row, name, value)
            row.note = str(form.get("note") or "").strip()[:255] or None
            add_staff_action(
                session, actor_from_staff(staff, shop_id=rid), action="gift_code_edit",
                target_type="gift_code", target_id=int(row.id),
            )
            await session.commit()
            return RedirectResponse(f"/gift-codes?ok={quote('تنظیمات کد ذخیره شد')}", status_code=303)
        except Exception as exc:
            from app.services.redact import user_safe_error

            await session.rollback()
            return RedirectResponse(
                f"/gift-codes?err={quote(user_safe_error(exc, fallback='خطا'))}",
                status_code=303,
            )

    @app.post("/plans/gift-codes/{code_id}/toggle")
    async def gift_codes_toggle(
        code_id: int,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        try:
            rid = gift_code_scope(staff)
        except PermissionError:
            return RedirectResponse("/home", status_code=303)
        row = (
            await session.execute(select(ChargeCode).where(ChargeCode.id == int(code_id)))
        ).scalar_one_or_none()
        if not row:
            return RedirectResponse("/gift-codes", status_code=303)
        if rid is None and row.reseller_id is not None:
            return RedirectResponse("/gift-codes", status_code=303)
        if rid is not None and int(row.reseller_id or 0) != int(rid):
            return RedirectResponse("/gift-codes", status_code=303)
        row.is_active = not bool(row.is_active)
        add_staff_action(
            session, actor_from_staff(staff, shop_id=rid), action="gift_code_toggle",
            target_type="gift_code", target_id=int(row.id),
        )
        await session.commit()
        return RedirectResponse("/gift-codes?ok=1", status_code=303)

    @app.post("/plans/gift-codes/{code_id}/delete")
    async def gift_codes_delete(
        code_id: int,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        try:
            rid = gift_code_scope(staff)
        except PermissionError:
            return RedirectResponse("/home", status_code=303)
        try:
            code = await delete_gift_code(
                session, code_id, shop_id=rid, actor=actor_from_staff(staff, shop_id=rid)
            )
        except ValueError as exc:
            await session.rollback()
            return RedirectResponse(f"/gift-codes?err={quote(str(exc))}", status_code=303)
        return RedirectResponse(f"/gift-codes?ok={quote('کد حذف شد: ' + code)}", status_code=303)

    @app.get("/settings/shop-export")
    async def shop_export(
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        if not (is_platform_admin(staff) or can_shop(authz_from_staff(staff), "shop_settings")):
            return RedirectResponse("/home", status_code=303)
        rid = None if is_platform_admin(staff) else shop_owner_id(staff)
        data = await export_shop_bundle(session, reseller_id=rid)
        body = shop_bundle_to_json(data).encode("utf-8")
        return Response(
            content=body,
            media_type="application/json; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="pgclock-shop-bundle.json"',
                "Cache-Control": "no-store, private",
            },
        )

    @app.post("/settings/shop-import")
    async def shop_import(
        request: Request,
        file: UploadFile = File(...),
        replace_plans: str = Form(""),
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        if not (is_platform_admin(staff) or can_shop(authz_from_staff(staff), "shop_settings")):
            return RedirectResponse("/home", status_code=303)
        rid = None if is_platform_admin(staff) else shop_owner_id(staff)
        back = "/settings?tab=backup&" if is_platform_admin(staff) else "/shop-settings?"
        try:
            raw = await file.read(MAX_SHOP_BUNDLE_BYTES + 1)
            if len(raw) > MAX_SHOP_BUNDLE_BYTES:
                raise ValueError("حجم فایل تنظیمات بیش از حد مجاز است")
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ValueError("فایل انتخاب‌شده JSON معتبر خروجی تنظیمات نیست") from None
            stats = await import_shop_bundle(
                session,
                payload,
                reseller_id=rid,
                replace_plans=(replace_plans or "").strip() in {"1", "on", "true"},
                staff=staff,
            )
        except ValueError as exc:
            await rollback_quiet(session)
            return RedirectResponse(f"{back}err={quote(str(exc) or 'خطای ایمپورت')}", status_code=303)
        except Exception:
            await rollback_quiet(session)
            logger.exception("shop settings import failed")
            message = "ورود تنظیمات انجام نشد و چیزی تغییر نکرد؛ جزئیات در لاگ سرور ثبت شد."
            return RedirectResponse(f"{back}err={quote(message)}", status_code=303)
        msg = f"وارد شد: {stats.get('settings', 0)} تنظیمات، {stats.get('plans', 0)} پلن"
        if stats.get("deleted") or stats.get("deactivated"):
            msg += (
                f"؛ پلن‌های قبلی: {stats.get('deleted', 0)} حذف شد و "
                f"{stats.get('deactivated', 0)} که سابقهٔ فروش داشت غیرفعال شد"
            )
        return RedirectResponse(f"{back}ok={quote(msg)}", status_code=303)

    @app.get("/home/pg-health")
    async def home_pg_health(
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        from fastapi import HTTPException

        from app.services.action_center import check_pg_connection
        from app.services.authz import is_pg_panel_blocked

        if is_platform_admin(staff):
            data = await check_pg_connection()
        else:
            rid = shop_owner_id(staff)
            if not rid or is_pg_panel_blocked(staff):
                raise HTTPException(status_code=403, detail="دسترسی ندارید")
            data = await check_pg_connection(
                reseller_user_id=rid,
                session=session,
                allow_owner_fallback=False,
            )
        return JSONResponse(data)

    @app.post("/backup/verify-last")
    async def backup_verify_last(staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db)):
        from pathlib import Path

        from app.services.backup import list_backups, validate_backup_archive

        backups = list_backups()
        if not backups:
            return RedirectResponse(
                f"/settings?tab=backup&err={quote('بکاپی نیست')}", status_code=303
            )
        path = Path(str(backups[0].get("path") or ""))
        ok, err, _ = validate_backup_archive(path)
        await set_setting(session, "backup_last_verify_ok", "1" if ok else "0")
        await session.commit()
        if ok:
            return RedirectResponse(
                f"/settings?tab=backup&ok={quote('آخرین بکاپ سالم است')}",
                status_code=303,
            )
        return RedirectResponse(
            f"/settings?tab=backup&err={quote(err or 'بکاپ معیوب')}",
            status_code=303,
        )
