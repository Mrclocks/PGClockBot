"""The panel login page and its first step."""

from __future__ import annotations

import asyncio

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.login_guard import client_ip as _client_ip
from app.api.login_guard import login_blocked as _login_blocked
from app.api.login_guard import login_fail as _login_fail
from app.api.login_guard import login_success as _login_success
from app.db.models import (
    BotUser,
    ResellerProfile,
    Role,
)
from app.services.pg_panel_access import pg_panel_allowed
from app.services.resellers import (
    setup_is_complete,
)
from app.services.setup_wizard import (
    is_setup_complete,
)
from app.services.shop_ended import SHOP_ENDED_WEB, shop_has_ended
from app.services.web_auth import (
    admin_session_version,
    load_web_admin,
    verify_password_hash,
    verify_web_admin,
)


def register_login_pages(app: FastAPI, *, render, get_db, get_session_user, login_finisher, panel_redirect) -> None:  # noqa: C901 - moved unchanged; simplifying it is separate work
    @app.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request):
        if not is_setup_complete():
            return RedirectResponse("/", status_code=303)
        err = request.query_params.get("err")
        # With an error (often after cookie clear), always show the form.
        clear_stale_session = False
        if not err:
            sess = get_session_user(request)
            if sess:
                if sess.get("role") == "admin":
                    return panel_redirect(request, "/home")
                if sess.get("role") in {"pg_staff", "principal"}:
                    return panel_redirect(request, "/pg")
                # Reseller / sub-admin: web dashboard
                return panel_redirect(request, "/home")
            # Cookie present but invalid/expired — drop it so re-login is not CSRF-blocked.
            if request.cookies.get("session"):
                clear_stale_session = True
        page = render(
            request,
            "login.html",
            {
                "error": err,
                "username": "",
                "flash_ok": request.query_params.get("ok"),
            },
        )
        if err or clear_stale_session:
            # Belt-and-suspenders: drop leftover session when showing the login form.
            page.delete_cookie("session", path="/")
        return page

    @app.post("/login")
    async def login_submit(  # noqa: C901 - moved unchanged; simplifying it is separate work
        request: Request,
        username: str = Form(""),
        password: str = Form(""),
        session: AsyncSession = Depends(get_db),
    ):
        if not is_setup_complete():
            return RedirectResponse("/", status_code=303)

        ip = _client_ip(request)
        typed_user = (username or "").strip()
        # Rate-limit by IP and by username+IP so XFF spoofing (when TRUST_PROXY=1) is harder.
        limit_keys = [ip, f"{ip}|{typed_user.lower()}"]
        if any(_login_blocked(k) for k in limit_keys):
            return render(
                request,
                "login.html",
                {
                    "error": "تعداد تلاش‌های ناموفق زیاد است. ۱۵ دقیقه دیگر دوباره تلاش کنید.",
                    "username": typed_user,
                },
                status_code=429,
            )

        role = None
        display = (username or "").strip()
        u = display
        p = password or ""
        # Autofill / password-managers sometimes omit fields — never return raw 422 JSON.
        if not typed_user or not p:
            return render(
                request,
                "login.html",
                {
                    "error": "نام کاربری و رمز دسترسی الزامی است.",
                    "username": typed_user,
                },
                status_code=400,
            )
        permissions: list[str] = []
        pg_permissions: list[str] = []
        pg_user_actions: dict = {}
        pg_access: dict = {}
        pg_writes: dict = {}
        pg_admin_username = None
        bot_user_id = None
        pg_role_id = None
        reseller_pv = ""
        pg_credentials_ready = False
        pg_staff_id = None

        # Bind the login to the credential version before yielding for hashing;
        # a concurrent password change must not issue a session for the old password.
        owner_session_version = await asyncio.to_thread(admin_session_version)
        if await asyncio.to_thread(verify_web_admin, u, p):
            role = "admin"
            display = load_web_admin()["username"]
        else:
            # Reseller web credentials (self-serve wizard only — no referral-code login)
            from app.services.pg_staff_access import (
                PG_ACCESS_DENIED_MSG,
                access_by_web_username,
                enforce_pg_admin_web_gate,
                login_denial,
                resolve_pg_role_id_for_admin,
                staff_has_pg_auth_secret,
            )

            result = await session.execute(
                select(BotUser, ResellerProfile)
                .join(ResellerProfile, ResellerProfile.user_id == BotUser.id)
                .where(
                    ResellerProfile.web_username == u.strip().lower(),
                    BotUser.role == Role.RESELLER.value,
                )
            )
            row = result.first()
            if row:
                ru, profile = row
                if await asyncio.to_thread(verify_password_hash, p, profile.web_password_hash):
                    if not profile.is_active:
                        for k in limit_keys:
                            _login_fail(k)
                        ended = await shop_has_ended(session, profile)
                        return render(
                            request,
                            "login.html",
                            {"error": SHOP_ENDED_WEB if ended else PG_ACCESS_DENIED_MSG, "username": typed_user},
                            status_code=403,
                        )
                    if not setup_is_complete(profile):
                        for k in limit_keys:
                            _login_fail(k)
                        return render(
                            request,
                            "login.html",
                            {
                                "error": "راه‌اندازی پنل هنوز کامل نشده. از لینک تلگرام استفاده کنید.",
                                "username": typed_user,
                            },
                            status_code=400,
                        )
                    if profile.pg_admin_username:
                        allowed, deny_msg = await enforce_pg_admin_web_gate(
                            session, profile.pg_admin_username, revoke_if_missing=True
                        )
                        if not allowed:
                            # The password was right; an outage must not count toward lockout.
                            status_code, counts_as_failure = login_denial(deny_msg)
                            if counts_as_failure:
                                for k in limit_keys:
                                    _login_fail(k)
                            return render(
                                request,
                                "login.html",
                                {
                                    "error": deny_msg or PG_ACCESS_DENIED_MSG,
                                    "username": typed_user,
                                },
                                status_code=status_code,
                            )
                    from app.services.pg_access import (
                        map_pg_role_writes,
                        resolve_reseller_pg_features,
                        role_access_limits,
                        role_user_actions,
                    )

                    role = "reseller"
                    display = profile.web_username or ru.full_name or str(ru.telegram_id)
                    # Same ACL resolution as Bot (empty = deny; None = DEFAULT)
                    from app.services.authz import resolve_shop_permissions_from_profile

                    permissions = list(resolve_shop_permissions_from_profile(profile) or [])
                    bot_user_id = ru.id
                    pg_admin_username = profile.pg_admin_username
                    pg_role_id = int(profile.pg_role_id) if profile.pg_role_id else None
                    pg_client = None
                    if profile.pg_admin_username:
                        try:
                            from app.services.pasarguard import get_pg_for_reseller

                            pg_client = await get_pg_for_reseller(
                                session, int(profile.user_id)
                            )
                        except Exception:
                            pg_client = None
                        if pg_client is not None:
                            live_role = await resolve_pg_role_id_for_admin(
                                profile.pg_admin_username, client=pg_client
                            )
                            if live_role:
                                pg_role_id = int(live_role)
                                if profile.pg_role_id != pg_role_id:
                                    profile.pg_role_id = pg_role_id
                                    try:
                                        await session.commit()
                                    except Exception:
                                        await session.rollback()
                    if pg_client is not None:
                        pg_permissions, pg_role = await resolve_reseller_pg_features(
                            pg_role_id, client=pg_client
                        )
                    else:
                        pg_permissions, pg_role = [], None
                    if not pg_panel_allowed(profile):
                        pg_permissions, pg_role = [], None
                    pg_user_actions = role_user_actions(pg_role)
                    pg_access = role_access_limits(pg_role)
                    pg_writes = map_pg_role_writes(pg_role)
                    reseller_pv = (profile.web_password_hash or "")[:24]
            if not role:
                from app.services.pg_access import (
                    map_pg_role_writes,
                    resolve_reseller_pg_features,
                    role_access_limits,
                    role_user_actions,
                )

                staff_row = await access_by_web_username(session, u.strip().lower())
                if staff_row and await asyncio.to_thread(verify_password_hash, p, staff_row.web_password_hash):
                    if not staff_row.is_active:
                        for k in limit_keys:
                            _login_fail(k)
                        return render(
                            request,
                            "login.html",
                            {"error": PG_ACCESS_DENIED_MSG, "username": typed_user},
                            status_code=403,
                        )
                    allowed, deny_msg = await enforce_pg_admin_web_gate(
                        session, staff_row.pg_username, revoke_if_missing=True
                    )
                    if not allowed:
                        # The password was right; an outage must not count toward lockout.
                        status_code, counts_as_failure = login_denial(deny_msg)
                        if counts_as_failure:
                            for k in limit_keys:
                                _login_fail(k)
                        return render(
                            request,
                            "login.html",
                            {
                                "error": deny_msg or PG_ACCESS_DENIED_MSG,
                                "username": typed_user,
                            },
                            status_code=status_code,
                        )
                    # Re-load in case revoke removed the row
                    staff_row = await access_by_web_username(session, u.strip().lower())
                    if not staff_row or not staff_row.is_active:
                        for k in limit_keys:
                            _login_fail(k)
                        return render(
                            request,
                            "login.html",
                            {"error": PG_ACCESS_DENIED_MSG, "username": typed_user},
                            status_code=403,
                        )
                    role = "pg_staff"
                    display = staff_row.web_username
                    permissions = []
                    pg_admin_username = staff_row.pg_username
                    pg_credentials_ready = staff_has_pg_auth_secret(staff_row)
                    pg_staff_id = int(staff_row.id)
                    # Prefer stored role; refresh live when reachable
                    pg_role_id = (
                        int(staff_row.pg_role_id) if staff_row.pg_role_id else None
                    )
                    pg_client = None
                    try:
                        from app.services.pasarguard import get_pg_for_staff

                        pg_client = await get_pg_for_staff(
                            session, staff_id=int(staff_row.id)
                        )
                    except Exception:
                        pg_client = None
                    if pg_client is not None:
                        live_role = await resolve_pg_role_id_for_admin(
                            staff_row.pg_username, client=pg_client
                        )
                        if live_role:
                            pg_role_id = live_role
                        pg_permissions, pg_role = await resolve_reseller_pg_features(
                            pg_role_id, client=pg_client
                        )
                    else:
                        pg_permissions, pg_role = [], None
                    pg_user_actions = role_user_actions(pg_role)
                    pg_access = role_access_limits(pg_role)
                    pg_writes = map_pg_role_writes(pg_role)
                    reseller_pv = (staff_row.web_password_hash or "")[:24]
                    if not pg_permissions:
                        for k in limit_keys:
                            _login_fail(k)
                        return render(
                            request,
                            "login.html",
                            {
                                "error": "نقش پاسارگارد این ادمین هیچ دسترسی قابل‌نمایشی در وب‌پنل ندارد.",
                                "username": typed_user,
                            },
                            status_code=400,
                        )

            if not role:
                # Phase 2B: Level-1 OrgPrincipal independent Web identity
                from app.services.pg_access import (
                    map_pg_role_writes,
                    resolve_reseller_pg_features,
                    role_access_limits,
                    role_user_actions,
                )
                from app.services.pg_staff_access import resolve_pg_role_id_for_admin
                from app.services.principal_web_identity import (
                    PrincipalWebIdentityError,
                    authenticate_level1_web,
                    build_principal_session_payload,
                )

                try:
                    auth = await authenticate_level1_web(
                        session, username=u, password=p
                    )
                except PrincipalWebIdentityError as exc:
                    for k in limit_keys:
                        _login_fail(k)
                    return render(
                        request,
                        "login.html",
                        {"error": exc.message, "username": typed_user},
                        status_code=403,
                    )
                if auth is not None:
                    pg_role_id = None
                    pg_permissions = []
                    pg_user_actions = {}
                    pg_access = {}
                    pg_writes = {}
                    pg_client = None
                    if auth.pg_username:
                        try:
                            from app.services.pasarguard import get_pg_for_principal

                            pg_client = await get_pg_for_principal(
                                session, principal_id=int(auth.principal.id)
                            )
                        except Exception:
                            pg_client = None
                        if pg_client is not None:
                            live_role = await resolve_pg_role_id_for_admin(
                                auth.pg_username, client=pg_client
                            )
                            if live_role:
                                pg_role_id = int(live_role)
                    if pg_role_id and pg_client is not None:
                        pg_permissions, pg_role = await resolve_reseller_pg_features(
                            pg_role_id, client=pg_client
                        )
                        pg_user_actions = role_user_actions(pg_role)
                        pg_access = role_access_limits(pg_role)
                        pg_writes = map_pg_role_writes(pg_role)
                    for k in limit_keys:
                        _login_success(k)
                    payload = build_principal_session_payload(
                        auth,
                        permissions=[],
                        pg_permissions=pg_permissions,
                        pg_user_actions=pg_user_actions,
                        pg_access=pg_access,
                        pg_writes=pg_writes,
                        pg_role_id=pg_role_id,
                    )
                    home = "/pg" if pg_permissions else "/home"
                    return await login_finisher.password_accepted(request, session, payload, home)

        if not role:
            for k in limit_keys:
                _login_fail(k)
            return render(
                request,
                "login.html",
                {
                    "error": "نام کاربری یا رمز عبور اشتباه است. اگر تازه نصب کرده‌اید: python scripts/set_web_password.py",
                    "username": typed_user,
                },
                status_code=400,
            )

        for k in limit_keys:
            _login_success(k)
        payload = {
            "role": role,
            "username": display,
            "permissions": permissions,
            "pg_permissions": pg_permissions,
        }
        if role == "admin":
            payload["sv"] = owner_session_version
            payload["web_owner"] = True
        if bot_user_id is not None:
            payload["bot_user_id"] = bot_user_id
        if pg_admin_username:
            payload["pg_admin_username"] = pg_admin_username
        if role in {"reseller", "pg_staff"}:
            payload["pg_user_actions"] = pg_user_actions
            payload["pg_access"] = pg_access
            payload["pg_writes"] = pg_writes
            if pg_role_id:
                payload["pg_role_id"] = int(pg_role_id)
            if reseller_pv:
                payload["pv"] = reseller_pv
        if role == "pg_staff":
            payload["pg_credentials_ready"] = bool(pg_credentials_ready)
            if pg_staff_id is not None:
                payload["pg_staff_id"] = int(pg_staff_id)
        home = "/home" if role == "admin" else "/home"
        if role == "pg_staff":
            home = "/pg"
        elif role == "reseller":
            # Prefer web dashboard; fall back by shop/PG perms.
            home = "/home"
            if "dashboard" not in permissions and not pg_permissions:
                home = ""
                for path, key in (
                    ("/plans", "plans"),
                    ("/finance", "orders"),
                    ("/finance", "payments"),
                    ("/tickets", "tickets"),
                    ("/shop-settings", "shop_settings"),
                ):
                    if key in permissions:
                        home = path
                        break
            if not home:
                if "pg_users" in pg_permissions:
                    home = "/pg/users"
                elif "pg_overview" in pg_permissions:
                    home = "/pg"
                elif pg_permissions:
                    home = "/pg"
                else:
                    home = "/logout"
        return await login_finisher.password_accepted(request, session, payload, home)
