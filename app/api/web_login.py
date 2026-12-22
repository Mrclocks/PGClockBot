"""The end of a panel login: the optional second step, the recorded session and its cookie."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.login_guard import client_ip, login_blocked, login_fail, login_success
from app.services import two_factor
from app.services.setup_wizard import revoke_setup_gate
from app.services.web_sessions import SESSION_LIFETIME, account_of, end_session, open_session

logger = logging.getLogger(__name__)

SESSION_COOKIE = "session"
# Holds a login whose password was right while its code is asked for. Signed under its own salt, so it is
# never accepted as a session.
PENDING_COOKIE = "login_step"
PENDING_SECONDS = 5 * 60
CODE_PATH = "/login/code"
TOO_MANY = "تعداد تلاش‌های ناموفق زیاد است. ۱۵ دقیقه دیگر دوباره تلاش کنید."
WRONG_CODE = "کد درست نیست یا قبلاً استفاده شده است."
EXPIRED = "مهلت وارد کردن کد تمام شد؛ دوباره وارد شوید."

Redirect = Callable[[Request, str], RedirectResponse]


def set_session_cookie(response: Response, value: str, *, secure: bool) -> None:
    response.set_cookie(
        SESSION_COOKIE, value, httponly=True, samesite="lax", secure=secure,
        max_age=int(SESSION_LIFETIME.total_seconds()), path="/",
    )


class LoginFinisher:
    """Turns a login whose password was accepted into a session."""

    def __init__(
        self,
        *,
        render: Callable[..., HTMLResponse],
        get_signer: Callable[[], URLSafeTimedSerializer],
        cookie_secure: Callable[[Request], bool],
        redirect: Redirect,
    ) -> None:
        self.render = render
        self._signer = get_signer
        self._secure = cookie_secure
        self._redirect = redirect

    def _pending_signer(self) -> URLSafeTimedSerializer:
        return URLSafeTimedSerializer(self._signer().secret_key, salt="pgclock-login-step")

    async def password_accepted(
        self, request: Request, session: AsyncSession, payload: Mapping[str, Any], home: str
    ) -> Response:
        """The session at once, or the page asking for the second step when the account uses one."""
        if not await two_factor.is_enabled(session, account_of(payload)):
            return await self._open(request, session, payload, home)
        response = RedirectResponse(CODE_PATH, status_code=303)
        response.set_cookie(
            PENDING_COOKIE, self._pending_signer().dumps({"payload": dict(payload), "home": home}), httponly=True,
            samesite="lax", secure=self._secure(request), max_age=PENDING_SECONDS, path="/login",
        )
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    def pending(self, request: Request) -> tuple[dict[str, Any], str] | None:
        try:
            held = self._pending_signer().loads(request.cookies.get(PENDING_COOKIE) or "", max_age=PENDING_SECONDS)
        except BadSignature:
            return None
        return held["payload"], held["home"]

    async def code_entered(self, request: Request, session: AsyncSession, code: str) -> Response:
        held = self.pending(request)
        if held is None:
            return self.expired(request)
        payload, home = held
        account = account_of(payload)
        # Counted per account too: whoever knows the password may try codes from many addresses.
        keys = [client_ip(request), f"code|{account}"]
        if any(login_blocked(key) for key in keys):
            return self.page(request, error=TOO_MANY, status_code=429)
        if account is None or not await two_factor.accept_code(session, account, code):
            for key in keys:
                login_fail(key)
            return self.page(request, error=WRONG_CODE, status_code=400)
        for key in keys:
            login_success(key)
        response = await self._open(request, session, payload, home)
        response.delete_cookie(PENDING_COOKIE, path="/login")
        return response

    def page(self, request: Request, *, error: str = "", status_code: int = 200) -> HTMLResponse:
        return self.render(request, "login_code.html", {"error": error}, status_code=status_code)

    def expired(self, request: Request) -> Response:
        response = self.render(request, "login.html", {"error": EXPIRED, "username": ""}, status_code=400)
        response.delete_cookie(PENDING_COOKIE, path="/login")
        return response

    async def _open(
        self, request: Request, session: AsyncSession, payload: Mapping[str, Any], home: str
    ) -> Response:
        opened = await open_session(
            session, payload, ip=client_ip(request), user_agent=request.headers.get("user-agent") or ""
        )
        response = self._redirect(request, home)
        set_session_cookie(response, self._signer().dumps(opened), secure=self._secure(request))
        try:
            revoke_setup_gate()
        except OSError:
            logger.exception("revoke_setup_gate failed")
        response.delete_cookie("setup_gate", path="/")
        return response


def register_login_step_pages(
    app: FastAPI,
    *,
    finisher: LoginFinisher,
    get_db: Callable[..., Any],
    get_session_user: Callable[[Request], dict[str, Any] | None],
) -> None:
    @app.get(CODE_PATH, response_class=HTMLResponse)
    async def login_code_page(request: Request) -> Response:
        if finisher.pending(request) is None:
            return RedirectResponse("/login", status_code=303)
        return finisher.page(request)

    @app.post(CODE_PATH)
    async def login_code_submit(
        request: Request, code: str = Form(""), session: AsyncSession = Depends(get_db)
    ) -> Response:
        return await finisher.code_entered(request, session, code[:64])

    @app.post("/logout")
    async def logout_submit(request: Request, session: AsyncSession = Depends(get_db)) -> Response:
        user = get_session_user(request)
        if user and user.get("sid"):
            await end_session(session, user, str(user["sid"]))
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    @app.get("/logout", response_class=HTMLResponse)
    async def logout_page(request: Request) -> Response:
        """A link must not sign anyone out (another site could open it): a signed-in person confirms with a button."""
        if get_session_user(request):
            return finisher.render(request, "logout.html", {})
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response
