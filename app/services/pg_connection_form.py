"""Rules for the PasarGuard connection fields the setup wizard and the panel settings both save.

One sign-in method is kept: an API key (the username is optional and read from the panel) or a username with its
password, never both. The web panel port must not be PasarGuard's port unless the operator confirms it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass

from app.py_compat import TIMEOUT_ERRORS
from app.services.numbers import to_fa_digits
from app.services import pg_access
from app.services.link_errors import PASARGUARD_ERRORS, LinkFault
from app.services.pg_access import PG_CHECK_TIMEOUT_MSG
from app.services.setup_wizard import web_port_matches_pg_url

AUTH_API_KEY = "api_key"
AUTH_PASSWORD = "password"
MIN_PG_API_KEY_LENGTH = 16
TRUE_WORDS = frozenset({"1", "on", "true", "yes"})


class PgConnectionError(ValueError):
    """A connection field that cannot be saved; the message is worded for the operator.

    ``confirm`` names a warning the operator may accept and send again (the shared port).
    """

    confirm: str | None = None


class WebPortConflict(PgConnectionError):
    """The web panel port equals PasarGuard's port; saved only after the operator confirms it."""

    confirm = "same_port"


@dataclass(slots=True, frozen=True)
class PgCredentials:
    username: str
    password: str
    api_key: str

    @property
    def method(self) -> str:
        return AUTH_API_KEY if self.api_key else AUTH_PASSWORD


def is_checked(raw: object) -> bool:
    return str(raw or "").strip().lower() in TRUE_WORDS


def saved_auth_method(saved: Mapping[str, str]) -> str:
    """The method the saved settings use, for the page to preselect."""
    return AUTH_API_KEY if (saved.get("PG_API_KEY") or "").strip() else AUTH_PASSWORD


def pick_auth_method(raw: str | None, api_key_field: str | None) -> str:
    """The method the operator picked; a form without the choice means the key when one was typed."""
    method = (raw or "").strip().lower()
    if method in (AUTH_API_KEY, AUTH_PASSWORD):
        return method
    return AUTH_API_KEY if (api_key_field or "").strip() else AUTH_PASSWORD


def _api_key_credentials(username: str, password: str, api_key: str, saved: Mapping[str, str]) -> PgCredentials:
    if password:
        raise PgConnectionError("فقط یک روش اتصال: با کلید API، رمز پاسارگارد را خالی بگذارید.")
    if api_key and len(api_key) < MIN_PG_API_KEY_LENGTH:
        raise PgConnectionError("کلید API پاسارگارد کوتاه است — مقدار کامل را از پنل پاسارگارد کپی کنید.")
    key = api_key or (saved.get("PG_API_KEY") or "").strip()
    if not key:
        raise PgConnectionError("کلید API پاسارگارد را وارد کنید.")
    # The saved password is dropped: one sign-in method is kept, never both.
    return PgCredentials(username=username, password="", api_key=key)


def _password_credentials(username: str, password: str, api_key: str, saved: Mapping[str, str]) -> PgCredentials:
    if api_key:
        raise PgConnectionError("فقط یک روش اتصال: با نام کاربری و رمز، کلید API را خالی بگذارید.")
    if not username:
        raise PgConnectionError("نام کاربری پاسارگارد الزامی است.")
    secret = password or (saved.get("PG_PASSWORD") or "").strip()
    if not secret:
        raise PgConnectionError("رمز پاسارگارد الزامی است.")
    # The saved API key is dropped: one sign-in method is kept, never both.
    return PgCredentials(username=username, password=secret, api_key="")


def resolve_pg_credentials(
    *, method: str | None, username: str | None, password: str | None, api_key: str | None,
    saved: Mapping[str, str],
) -> PgCredentials:
    """The credentials to save for the picked method; an empty secret keeps the saved one, which no page shows.

    Filling the other method's secret too is refused instead of silently ignored.
    """
    name = (username or "").strip()
    secret = (password or "").replace("\r", "").strip()
    key = (api_key or "").replace("\r", "").strip()
    if pick_auth_method(method, key) == AUTH_API_KEY:
        return _api_key_credentials(name, secret, key, saved)
    return _password_credentials(name, secret, key, saved)


def check_web_port(port: int, base_url: str, *, allow_same_port: object) -> None:
    """Refuse a web panel port equal to PasarGuard's port unless the operator confirmed it."""
    if not web_port_matches_pg_url(port, base_url) or is_checked(allow_same_port):
        return
    raise WebPortConflict(
        f"پورت وب‌پنل ({to_fa_digits(port)}) با پورت پاسارگارد در آدرس آن یکی است. "
        "اگر ربات و پاسارگارد روی یک سرور باشند، دو برنامه نمی‌توانند هم‌زمان روی یک پورت باشند و یکی بالا نمی‌آید. "
        "پورت دیگری بگذارید (مثلاً ۹۰۰۰)، یا اگر پاسارگارد روی سرور دیگری است، «با همین پورت ادامه بده» را روشن کنید."
    )


async def verify_pg_login(credentials: PgCredentials, *, base_url: str) -> str:
    """Sign in with the credentials before they are saved; the admin's username as the panel names it.

    Fails closed: a refused login, a timeout or an admin the panel does not name raises ``PgConnectionError``.
    """
    try:
        caps = await asyncio.wait_for(
            # Looked up on the module so the probe stays one replaceable seam.
            pg_access.resolve_platform_pg_capabilities(
                username=credentials.username, password=credentials.password or None,
                api_key=credentials.api_key or None, base_url=base_url, use_cache=False,
            ),
            timeout=pg_access.PG_CHECK_TIMEOUT_SEC,
        )
    except TIMEOUT_ERRORS:
        raise PgConnectionError(PG_CHECK_TIMEOUT_MSG) from None
    if not caps.get("ok"):
        detail = caps.get("error") or "نامعتبر"
        if caps.get("fault") not in (None, LinkFault.LOGIN.value, LinkFault.UNKNOWN.value):
            # The panel never judged the login, so blaming the password would send the admin the wrong way.
            raise PgConnectionError(PASARGUARD_ERRORS[LinkFault(caps["fault"])])
        cause = "آدرس یا کلید API اشتباه" if credentials.api_key else "آدرس، نام کاربری یا رمز اشتباه"
        raise PgConnectionError(
            f"ورود به پاسارگارد ناموفق بود: {detail}. علت محتمل: {cause}. "
            "راه حل: اعتبارنامه همان ادمین متصل در پاسارگارد را وارد کنید (لزوماً owner پاسارگارد نیست)."
        )
    resolved = str(caps.get("username") or "").strip() or credentials.username
    if not resolved:
        raise PgConnectionError("نام کاربری ادمین از پاسارگارد خوانده نشد؛ آن را هم وارد کنید.")
    return resolved
