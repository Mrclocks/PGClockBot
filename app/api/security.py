"""Account security — change web panel username / password (every panel role)."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.account_security_pages import security_context
from app.api.web_login import set_session_cookie
from app.config import get_settings
from app.db.models import ResellerProfile
from app.services.principal_web_identity import password_version
from app.services.representative_passwords import change_principal_password
from app.services.resellers import apply_reseller_panel_password
from app.services.setup_wizard import update_env_keys
from app.services.shop_identity import align_web_login, load_shop_login
from app.services.shop_scope import shop_owner_id
from app.services.web_auth import (
    change_web_admin_password,
    change_web_admin_username,
    load_web_admin,
    validate_password_strength,
    validate_web_username,
    verify_password_hash,
    verify_web_admin,
)

# Logins that carry their PasarGuard admin's name: only the password changes.
FIXED_LOGIN_ROLES = frozenset({"reseller", "principal"})


def register_security_pages(app, *, render, require_staff, get_db, get_signer, cookie_secure):
    def _refresh_session(request: Request, staff: dict, *, username: str, pv: str | None = None) -> RedirectResponse:
        from app.services.web_auth import admin_session_version

        # The signed payload, not the enriched staff dict: it names the recorded session.
        payload = dict(request.state.session_payload)
        payload["username"] = username
        if payload.get("role") == "admin":
            payload["sv"] = admin_session_version()
        if pv is not None:
            payload["pv"] = pv
        resp = RedirectResponse("/security?ok=" + quote("ذخیره شد"), status_code=303)
        set_session_cookie(resp, get_signer().dumps(payload), secure=cookie_secure(request))
        return resp

    def _err(msg: str) -> RedirectResponse:
        return RedirectResponse("/security?err=" + quote(msg), status_code=303)

    @app.get("/security", response_class=HTMLResponse)
    async def security_page(
        request: Request,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.platform_identity import identity_help_fa

        rid = shop_owner_id(staff) if staff.get("role") == "reseller" else None
        shop_login = await load_shop_login(session, rid) if rid else None
        return render(
            request,
            "security.html",
            {
                "staff": staff,
                "current_username": staff.get("username") or "",
                "principal_login": (staff.get("pg_admin_username") or staff.get("username") or "")
                if staff.get("role") == "principal" else "",
                "shop_login": shop_login,
                "identity_help": identity_help_fa(staff.get("role")),
                **await security_context(request, session),
                "flash_ok": request.query_params.get("ok"),
                "flash_err": request.query_params.get("err"),
            },
        )

    @app.post("/security/credentials")
    async def security_change_credentials(
        request: Request,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
        old_username: str = Form(""),
        current_password: str = Form(""),
        new_username: str = Form(""),
        new_password: str = Form(""),
    ):
        role = staff.get("role")
        old_u = (old_username or "").strip()
        new_u = (new_username or "").strip()
        cur_pass = current_password or ""
        new_pass = new_password or ""

        # A representative's login is fixed to its PasarGuard admin, so the form has no new username for it.
        if not old_u or not cur_pass or not new_pass or (not new_u and role not in FIXED_LOGIN_ROLES):
            return _err("همه فیلدها الزامی هستند")

        ok, err = validate_password_strength(new_pass)
        if not ok:
            return _err(err)

        if role == "admin":
            admin = load_web_admin()
            stored_user = (admin.get("username") or "").strip()
            session_user = (staff.get("username") or "").strip()
            if old_u not in {stored_user, session_user} or not verify_web_admin(stored_user, cur_pass):
                return _err("یوزر یا رمز قدیم اشتباه است")

            cleaned, uerr = validate_web_username(new_u, lowercase=False)
            if uerr:
                return _err(uerr)

            # Avoid colliding with reseller / pg_staff web usernames (case-insensitive)
            from app.db.models import PgStaffAccess

            res_rows = (
                await session.execute(
                    select(ResellerProfile.web_username).where(
                        ResellerProfile.web_username.is_not(None)
                    )
                )
            ).scalars().all()
            if any((u or "").lower() == cleaned.lower() for u in res_rows):
                return _err("این نام کاربری قبلاً برای یک نماینده گرفته شده")
            staff_rows = (
                await session.execute(
                    select(PgStaffAccess.web_username).where(
                        PgStaffAccess.web_username.is_not(None)
                    )
                )
            ).scalars().all()
            if any((u or "").lower() == cleaned.lower() for u in staff_rows):
                return _err("این نام کاربری قبلاً برای دسترسی وب ادمین پاسارگارد گرفته شده")

            try:
                if cleaned != stored_user:
                    saved = change_web_admin_username(cleaned)
                    update_env_keys({"WEB_ADMIN_USER": saved})
                    get_settings.cache_clear()
                else:
                    saved = stored_user
                if new_pass:
                    change_web_admin_password(new_pass)
            except ValueError as e:
                return _err(str(e))
            return _refresh_session(request, staff, username=saved)

        if role == "pg_staff":
            from app.services.pg_staff_access import (
                access_by_web_username,
                change_staff_credentials,
            )

            web_u = (staff.get("username") or "").strip().lower()
            row = await access_by_web_username(session, web_u)
            if not row or not row.is_active:
                return RedirectResponse("/logout", status_code=303)
            updated, serr = await change_staff_credentials(
                session,
                row,
                old_username=old_u,
                current_password=cur_pass,
                new_username=new_u,
                new_password=new_pass,
            )
            if serr:
                return _err(serr)
            return _refresh_session(
                request,
                staff,
                username=updated.web_username,
                pv=(updated.web_password_hash or "")[:24],
            )

        change = {"principal": _change_principal_credentials, "reseller": _change_shop_credentials}.get(str(role))
        if change is None:
            return RedirectResponse("/logout", status_code=303)
        return await change(
            request, staff, session, old_u=old_u, cur_pass=cur_pass, new_u=new_u, new_pass=new_pass
        )

    async def _change_principal_credentials(
        request: Request, staff: dict, session: AsyncSession, *,
        old_u: str, cur_pass: str, new_u: str, new_pass: str,
    ) -> RedirectResponse:
        _ = new_u  # the login keeps the panel admin's name
        try:
            identity = await change_principal_password(
                session,
                identity_id=int(staff.get("web_identity_id") or 0),
                old_username=old_u,
                current_password=cur_pass,
                new_password=new_pass,
            )
        except ValueError as e:
            return _err(str(e))
        return _refresh_session(
            request, staff, username=identity.web_username, pv=password_version(identity.web_password_hash)
        )

    async def _new_shop_login(session: AsyncSession, profile: ResellerProfile, new_u: str) -> str:
        """The login after the change: the PasarGuard admin name when the shop has one."""
        if (profile.pg_admin_username or "").strip():
            return await align_web_login(session, profile)
        if not new_u:
            raise ValueError("همه فیلدها الزامی هستند")
        cleaned, uerr = validate_web_username(new_u, lowercase=True)
        if uerr:
            raise ValueError(uerr)
        if cleaned != (profile.web_username or ""):
            from app.services.pg_staff_access import access_by_web_username

            clash = await session.execute(
                select(ResellerProfile).where(
                    ResellerProfile.web_username == cleaned,
                    ResellerProfile.id != profile.id,
                )
            )
            if clash.scalar_one_or_none() or await access_by_web_username(session, cleaned):
                raise ValueError("این نام کاربری قبلاً گرفته شده")
            if cleaned == (load_web_admin().get("username") or "").strip().lower():
                raise ValueError("این نام کاربری برای ادمین اصلی رزرو است")
            profile.web_username = cleaned
        return cleaned

    async def _change_shop_credentials(
        request: Request,
        staff: dict,
        session: AsyncSession,
        *,
        old_u: str,
        cur_pass: str,
        new_u: str,
        new_pass: str,
    ) -> RedirectResponse:
        rid = shop_owner_id(staff)
        if not rid:
            return RedirectResponse("/logout", status_code=303)
        profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == rid))
        current_u = (profile.web_username if profile else "") or (staff.get("username") or "")
        if (
            not profile
            or old_u.lower() != str(current_u).lower()
            or not verify_password_hash(cur_pass, profile.web_password_hash)
        ):
            return _err("یوزر یا رمز قدیم اشتباه است")
        try:
            login = await _new_shop_login(session, profile, new_u)
            await apply_reseller_panel_password(session, profile, new_pass, sync_pg=True)
        except ValueError as e:
            return _err(str(e))
        await session.commit()
        return _refresh_session(
            request,
            staff,
            username=profile.web_username or login,
            pv=(profile.web_password_hash or "")[:24],
        )

    # Back-compat aliases — redirect into the unified credentials flow semantics
    @app.post("/security/username")
    async def security_change_username_legacy(
        request: Request,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
        current_password: str = Form(""),
        new_username: str = Form(""),
    ):
        # Keep old password unchanged: require new_password empty path via credentials is not possible;
        # preserve previous username-only behavior.
        role = staff.get("role")
        if role == "admin":
            if not verify_web_admin(load_web_admin().get("username") or "", current_password):
                if not verify_web_admin(staff.get("username") or "", current_password):
                    return _err("رمز فعلی اشتباه است")
            cleaned, err = validate_web_username(new_username, lowercase=False)
            if err:
                return _err(err)
            # Same collision guards as /security/credentials (Owner rename).
            from app.db.models import PgStaffAccess

            res_rows = (
                await session.execute(
                    select(ResellerProfile.web_username).where(
                        ResellerProfile.web_username.is_not(None)
                    )
                )
            ).scalars().all()
            if any((u or "").lower() == cleaned.lower() for u in res_rows):
                return _err("این نام کاربری قبلاً برای یک نماینده گرفته شده")
            staff_rows = (
                await session.execute(
                    select(PgStaffAccess.web_username).where(
                        PgStaffAccess.web_username.is_not(None)
                    )
                )
            ).scalars().all()
            if any((u or "").lower() == cleaned.lower() for u in staff_rows):
                return _err("این نام کاربری قبلاً برای دسترسی وب ادمین پاسارگارد گرفته شده")
            try:
                saved = change_web_admin_username(cleaned)
                update_env_keys({"WEB_ADMIN_USER": saved})
                get_settings.cache_clear()
            except ValueError as e:
                return _err(str(e))
            return _refresh_session(request, staff, username=saved)

        if role == "pg_staff":
            return _err("از فرم یکپارچه تغییر یوزر و رمز استفاده کنید")

        if role != "reseller":
            return RedirectResponse("/logout", status_code=303)

        from app.services.shop_scope import shop_owner_id

        rid = shop_owner_id(staff)
        if not rid:
            return RedirectResponse("/logout", status_code=303)
        result = await session.execute(
            select(ResellerProfile).where(ResellerProfile.user_id == rid)
        )
        profile = result.scalar_one_or_none()
        if not profile or not verify_password_hash(current_password, profile.web_password_hash):
            return _err("رمز فعلی اشتباه است")
        cleaned, err = validate_web_username(new_username, lowercase=True)
        if err:
            return _err(err)
        # Phase D / unified login: match /security/credentials — web == pg username.
        pg_u = (profile.pg_admin_username or "").strip().lower()
        if pg_u and cleaned != pg_u:
            return _err(
                "نام کاربری باید همان یوزر پاسارگارد باشد (ورود یکپارچه وب‌پنل و پاسارگارد)"
            )
        clash = await session.execute(
            select(ResellerProfile).where(
                ResellerProfile.web_username == cleaned,
                ResellerProfile.id != profile.id,
            )
        )
        if clash.scalar_one_or_none():
            return _err("این نام کاربری قبلاً گرفته شده")
        from app.services.pg_staff_access import access_by_web_username

        if await access_by_web_username(session, cleaned):
            return _err("این نام کاربری قبلاً گرفته شده")
        admin_u = (load_web_admin().get("username") or "").strip().lower()
        if cleaned == admin_u:
            return _err("این نام کاربری برای ادمین اصلی رزرو است")
        profile.web_username = cleaned
        await session.commit()
        return _refresh_session(
            request,
            staff,
            username=cleaned,
            pv=(profile.web_password_hash or "")[:24],
        )

    @app.post("/security/password")
    async def security_change_password_legacy(
        request: Request,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
        current_password: str = Form(""),
        new_password: str = Form(""),
        new_password2: str = Form(""),
    ):
        if new_password != new_password2:
            return _err("تکرار رمز جدید مطابقت ندارد")
        ok, err = validate_password_strength(new_password)
        if not ok:
            return _err(err)

        role = staff.get("role")
        if role == "admin":
            if not verify_web_admin(load_web_admin().get("username") or "", current_password):
                return _err("رمز فعلی اشتباه است")
            try:
                change_web_admin_password(new_password)
            except ValueError as e:
                return _err(str(e))
            return _refresh_session(
                request, staff, username=load_web_admin().get("username") or staff.get("username") or "admin"
            )

        if role == "pg_staff":
            return _err("از فرم یکپارچه تغییر یوزر و رمز استفاده کنید")

        if role != "reseller":
            return RedirectResponse("/logout", status_code=303)

        from app.services.shop_scope import shop_owner_id

        rid = shop_owner_id(staff)
        if not rid:
            return RedirectResponse("/logout", status_code=303)
        result = await session.execute(
            select(ResellerProfile).where(ResellerProfile.user_id == rid)
        )
        profile = result.scalar_one_or_none()
        if not profile or not verify_password_hash(current_password, profile.web_password_hash):
            return _err("رمز فعلی اشتباه است")
        try:
            await apply_reseller_panel_password(session, profile, new_password, sync_pg=True)
        except ValueError as e:
            return _err(str(e))
        await session.commit()
        return _refresh_session(
            request,
            staff,
            username=profile.web_username or staff.get("username") or "",
            pv=(profile.web_password_hash or "")[:24],
        )
