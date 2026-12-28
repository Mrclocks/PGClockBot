"""Outbound proxy routing: which connections leave through an admin-configured proxy.

Three routes can each use their own proxy address from ``.env``: Telegram, the PasarGuard panel
and payment gateways. They are separate because the need runs in opposite directions: a server in
Iran needs a foreign exit for Telegram, while a server abroad may need an Iranian exit for Iranian
payment gateways. Every other connection is untouched.

Every client for a route is built here, so a route can never be half applied, and each one records
the outcome of its real traffic so the panel can show whether the route works without a test call.
"""

from __future__ import annotations

import importlib.util
import ipaddress
import logging
import re
import ssl
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import httpx
from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError
from aiogram.methods import TelegramMethod
from aiogram.methods.base import Response

from app.config import get_settings
from app.py_compat import StrEnum

logger = logging.getLogger(__name__)


class ProxyRoute(StrEnum):
    TELEGRAM = "telegram"
    PANEL = "panel"
    PAYMENT = "payment"
    AI = "ai"


ROUTE_ENV_KEYS: dict[ProxyRoute, str] = {
    ProxyRoute.TELEGRAM: "TELEGRAM_PROXY_URL",
    ProxyRoute.PANEL: "PANEL_PROXY_URL",
    ProxyRoute.PAYMENT: "PAYMENT_PROXY_URL",
    ProxyRoute.AI: "AI_PROXY_URL",
}

# Schemes every client here can speak: aiohttp-socks (Telegram) and httpx (panel, payments).
# DNS is always resolved by the proxy, so a plain ``socks5://`` behaves like ``socks5h://``:
# a local resolver in Iran answers Telegram's name with a blocked address.
SUPPORTED_SCHEMES = frozenset({"http", "socks5", "socks5h"})
PROXY_URL_MAX_LENGTH = 512
_HOSTNAME_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
_FORBIDDEN_CHARS_RE = re.compile(r"[\s\x00-\x1f\x7f]")


class ProxyUrlError(ValueError):
    """The proxy address cannot be used; the message is safe to show to an admin."""


@dataclass(frozen=True, slots=True)
class ProxyTarget:
    scheme: str
    host: str
    port: int
    username: str = ""
    password: str = ""

    @property
    def is_socks(self) -> bool:
        return self.scheme == "socks5"

    def _url(self, scheme: str) -> str:
        auth = ""
        if self.username or self.password:
            auth = f"{quote(self.username, safe='')}:{quote(self.password, safe='')}@"
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{scheme}://{auth}{host}:{self.port}"

    @property
    def httpx_url(self) -> str:
        return self._url("socks5h" if self.is_socks else "http")

    @property
    def aiohttp_url(self) -> str:
        # aiogram always asks aiohttp-socks for remote DNS, and python-socks only reads "socks5".
        return self._url("socks5" if self.is_socks else "http")

    @property
    def env_value(self) -> str:
        return self.httpx_url

    @property
    def display(self) -> str:
        """The address without credentials, for logs and the panel."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        auth = "***@" if self.username or self.password else ""
        return f"{'socks5' if self.is_socks else 'http'}://{auth}{host}:{self.port}"


def _validated_host(host: str) -> str:
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    if not _HOSTNAME_RE.match(host):
        raise ProxyUrlError("نام میزبان پروکسی معتبر نیست")
    return host.lower()


def parse_proxy_url(raw: str | None) -> ProxyTarget | None:
    """Parse an admin-entered proxy address; ``None`` when empty (direct connection)."""
    value = (raw or "").strip()
    if not value:
        return None
    if len(value) > PROXY_URL_MAX_LENGTH:
        raise ProxyUrlError("آدرس پروکسی بیش از حد طولانی است")
    if _FORBIDDEN_CHARS_RE.search(value):
        raise ProxyUrlError("آدرس پروکسی نباید فاصله یا کاراکتر کنترلی داشته باشد")
    parts = urlsplit(value)
    scheme = parts.scheme.lower()
    if scheme not in SUPPORTED_SCHEMES:
        raise ProxyUrlError("نوع پروکسی باید socks5 یا http باشد")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ProxyUrlError("آدرس پروکسی فقط شامل میزبان و پورت است")
    try:
        port = parts.port
    except ValueError:
        raise ProxyUrlError("پورت پروکسی معتبر نیست") from None
    if not parts.hostname or port is None or not 1 <= port <= 65535:
        raise ProxyUrlError("آدرس پروکسی باید میزبان و پورت داشته باشد")
    return ProxyTarget(
        scheme="socks5" if scheme.startswith("socks5") else "http",
        host=_validated_host(parts.hostname),
        port=port,
        username=unquote(parts.username or ""),
        password=unquote(parts.password or ""),
    )


@lru_cache(maxsize=16)
def _parse_configured(raw: str) -> tuple[ProxyTarget | None, str]:
    try:
        return parse_proxy_url(raw), ""
    except ProxyUrlError as exc:
        logger.error("Ignoring invalid proxy address in .env (%s); connecting directly", exc)
        return None, str(exc)


def _configured_raw(route: ProxyRoute) -> str:
    return str(getattr(get_settings(), ROUTE_ENV_KEYS[route].lower(), "") or "")


SOCKS_NOT_INSTALLED = "پشتیبانی SOCKS هنوز نصب نشده؛ تا نصب و راه‌اندازی مجدد، مستقیم وصل می‌شود"


def socks_support_installed() -> bool:
    """SOCKS needs two optional packages, installed in the background after an update."""
    return all(importlib.util.find_spec(name) is not None for name in ("aiohttp_socks", "socksio"))


def _usable(raw: str) -> tuple[ProxyTarget | None, str]:
    target, reason = _parse_configured(raw)
    if target is not None and target.is_socks and not socks_support_installed():
        return None, SOCKS_NOT_INSTALLED
    return target, reason


def configured_proxy(route: ProxyRoute) -> ProxyTarget | None:
    """The proxy this route uses now; an address that cannot be used yet falls back to direct."""
    return _usable(_configured_raw(route))[0]


@dataclass(slots=True)
class _RouteHealth:
    last_ok_at: datetime | None = None
    last_error_at: datetime | None = None
    last_error_kind: str = ""


_health: dict[ProxyRoute, _RouteHealth] = {route: _RouteHealth() for route in ProxyRoute}


def record_success(route: ProxyRoute) -> None:
    _health[route].last_ok_at = datetime.now(timezone.utc)


def record_failure(route: ProxyRoute, exc: BaseException) -> None:
    health = _health[route]
    health.last_error_at = datetime.now(timezone.utc)
    # The class name only: exception text can carry tokens or proxy credentials.
    health.last_error_kind = type(exc).__name__


@dataclass(frozen=True, slots=True)
class RouteStatus:
    route: ProxyRoute
    env_key: str
    mode: str  # "direct" | "proxy" | "invalid"
    proxy_display: str
    invalid_reason: str
    last_ok_at: datetime | None
    last_error_at: datetime | None
    last_error_kind: str

    @property
    def is_failing(self) -> bool:
        if self.last_error_at is None:
            return False
        return self.last_ok_at is None or self.last_error_at > self.last_ok_at


def route_status(route: ProxyRoute) -> RouteStatus:
    raw = _configured_raw(route).strip()
    target, invalid_reason = _usable(raw)
    mode = "proxy" if target else ("invalid" if raw else "direct")
    health = _health[route]
    return RouteStatus(
        route=route,
        env_key=ROUTE_ENV_KEYS[route],
        mode=mode,
        proxy_display=target.display if target else "",
        invalid_reason=invalid_reason,
        last_ok_at=health.last_ok_at,
        last_error_at=health.last_error_at,
        last_error_kind=health.last_error_kind,
    )


def terminal_mode_text(status: RouteStatus) -> str:
    """How a route connects, in English for the server terminal, without credentials."""
    if status.mode == "proxy":
        return status.proxy_display
    if status.invalid_reason == SOCKS_NOT_INSTALLED:
        return "SOCKS support not installed yet (connecting directly)"
    if status.mode == "invalid":
        return "invalid address (connecting directly)"
    return "direct"


def all_route_statuses() -> list[RouteStatus]:
    return [route_status(route) for route in ProxyRoute]


# The TLS settings aiogram made for the first direct session; reading the certificate list again for every
# bot costs each one more than half a megabyte. A proxied session has none of its own.
_shared_tls: ssl.SSLContext | None = None
# pydantic forgets an answer type nobody holds and would build it again for every single reply. One entry per
# Telegram method that was used, so its size is bounded by aiogram itself.
_answer_types: dict[type[TelegramMethod[Any]], type[Response[Any]]] = {}


class _RecordingAiohttpSession(AiohttpSession):
    """aiogram session that notes whether Telegram answered, to show the route's health."""

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self._share_tls()

    def _share_tls(self) -> None:
        global _shared_tls
        # aiogram's private options; a release without them simply keeps one set of settings per session.
        connector_options = getattr(self, "_connector_init", {})
        own = connector_options.get("ssl")
        if not isinstance(own, ssl.SSLContext):
            return
        if _shared_tls is None:
            _shared_tls = own
        connector_options["ssl"] = _shared_tls

    def check_response(self, bot: Bot, method: TelegramMethod[Any], status_code: int, content: str) -> Response[Any]:
        kind = type(method)
        if kind not in _answer_types:
            _answer_types[kind] = Response[method.__returning__]  # type: ignore[name-defined]
        return super().check_response(bot, method, status_code, content)

    async def make_request(self, bot: Bot, method: TelegramMethod[Any], *args: Any, **kwargs: Any) -> Any:
        try:
            result = await super().make_request(bot, method, *args, **kwargs)
        except TelegramNetworkError as exc:
            record_failure(ProxyRoute.TELEGRAM, exc)
            raise
        except TelegramAPIError:
            record_success(ProxyRoute.TELEGRAM)
            raise
        record_success(ProxyRoute.TELEGRAM)
        return result


def telegram_session() -> AiohttpSession:
    """A new aiogram session for one ``Bot``; it goes through the Telegram proxy when set."""
    target = configured_proxy(ProxyRoute.TELEGRAM)
    return _RecordingAiohttpSession(proxy=target.aiohttp_url if target else None)


class _RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self, route: ProxyRoute, inner: httpx.AsyncBaseTransport) -> None:
        self._route = route
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            response = await self._inner.handle_async_request(request)
        except httpx.TransportError as exc:
            record_failure(self._route, exc)
            raise
        record_success(self._route)
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


def route_transport(route: ProxyRoute, **transport_options: Any) -> httpx.AsyncBaseTransport:
    """An httpx transport for ``route``; proxy settings in the environment are never used."""
    target = configured_proxy(route)
    inner = httpx.AsyncHTTPTransport(
        proxy=target.httpx_url if target else None, trust_env=False, **transport_options
    )
    return _RecordingTransport(route, inner)


def route_http_client(route: ProxyRoute, **client_options: Any) -> httpx.AsyncClient:
    """An httpx client whose requests follow ``route``'s proxy setting."""
    return httpx.AsyncClient(transport=route_transport(route), trust_env=False, **client_options)


def startup_summary() -> str:
    """One log line naming how each route connects, without credentials."""
    parts = []
    for status in all_route_statuses():
        shown = {"proxy": status.proxy_display, "invalid": "invalid (direct)"}.get(status.mode, "direct")
        parts.append(f"{status.route.value}={shown}")
    return "Outbound routes: " + ", ".join(parts)
