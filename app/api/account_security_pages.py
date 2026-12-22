"""«حساب و امنیت»: the optional second login step and the list of signed-in browsers."""

from __future__ import annotations

import base64
from collections.abc import Callable
from io import BytesIO
from typing import Any
from urllib.parse import quote

import qrcode
from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from itsdangerous import URLSafeTimedSerializer
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.login_guard import client_ip, login_blocked, login_fail, login_success
from app.api.web_login import TOO_MANY, set_session_cookie
from app.services import two_factor
from app.services.web_sessions import account_of, current_password_matches, end_other_sessions, end_session, list_sessions

PAGE = "/security"


def _back(*, ok: str = "", err: str = "") -> RedirectResponse:
    query = f"ok={quote(ok)}" if ok else f"err={quote(err)}"
    return RedirectResponse(f"{PAGE}?{query}", status_code=303)


def _qr_data_uri(text: str) -> str:
    image = qrcode.make(text, box_size=6, border=2)
    buffer = BytesIO()
    image.save(buffer, "PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


async def security_context(request: Request, session: AsyncSession) -> dict[str, Any]:
    """What the security page shows about the signed-in account's second step and sessions."""
    payload = request.state.session_payload
    account = account_of(payload)
    enabled = await two_factor.is_enabled(session, account)
    secret = await two_factor.pending_secret(session, account) if account and not enabled else None
    return {
        "two_factor_on": enabled,
        "recovery_left": await two_factor.recovery_codes_left(session, account) if enabled and account else 0,
        "setup_secret": secret,
        "setup_qr": _qr_data_uri(two_factor.setup_uri(secret, str(payload.get("username") or ""))) if secret else "",
        "web_sessions": await list_sessions(session, payload),
    }


def register_account_security_pages(
    app: FastAPI,
    *,
    render: Callable[..., HTMLResponse],
    require_staff: Callable[..., Any],
    get_db: Callable[..., Any],
    get_signer: Callable[[], URLSafeTimedSerializer],
    cookie_secure: Callable[[Request], bool],
) -> None:
    @app.post(PAGE + "/two-factor/start")
    async def two_factor_start(
        request: Request, password: str = Form(""), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        payload = request.state.session_payload
        account = account_of(payload)
        keys = [f"confirm|{account}", client_ip(request)]
        if any(login_blocked(key) for key in keys):
            return _back(err=TOO_MANY)
        if account is None or not await current_password_matches(session, payload, password):
            for key in keys:
                login_fail(key)
            return _back(err="رمز فعلی اشتباه است")
        login_success(keys[0])
        try:
            await two_factor.begin_setup(session, account)
        except ValueError as exc:
            return _back(err=str(exc))
        return RedirectResponse(PAGE + "#two-factor", status_code=303)

    @app.post(PAGE + "/two-factor/enable")
    async def two_factor_enable(
        request: Request, code: str = Form(""), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        account = account_of(request.state.session_payload) or ""
        try:
            codes = await two_factor.finish_setup(session, account, code[:64])
        except ValueError as exc:
            return _back(err=str(exc))
        # Shown in this answer only: the server keeps no readable copy.
        return render(request, "security_recovery_codes.html", {"staff": staff, "recovery_codes": codes})

    @app.post(PAGE + "/two-factor/off")
    async def two_factor_off(
        request: Request, code: str = Form(""), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        account = account_of(request.state.session_payload) or ""
        key = f"code|{account}"
        if login_blocked(key):
            return _back(err=TOO_MANY)
        if not await two_factor.accept_code(session, account, code[:64]):
            login_fail(key)
            return _back(err="کد درست نیست یا قبلاً استفاده شده است.")
        login_success(key)
        await two_factor.turn_off(session, account)
        return _back(ok="ورود دومرحله‌ای خاموش شد")

    @app.post(PAGE + "/sessions/end")
    async def session_end(
        request: Request, sid: str = Form(""), staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ) -> Response:
        ended = await end_session(session, request.state.session_payload, sid[:32])
        return _back(ok="آن دستگاه از پنل خارج شد") if ended else _back(err="این نشست پیدا نشد یا قبلاً بسته شده است")

    @app.post(PAGE + "/sessions/end-others")
    async def sessions_end_others(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db)
    ) -> Response:
        payload = await end_other_sessions(session, request.state.session_payload)
        response = _back(ok="همهٔ دستگاه‌های دیگر از پنل خارج شدند")
        set_session_cookie(response, get_signer().dumps(payload), secure=cookie_secure(request))
        return response
