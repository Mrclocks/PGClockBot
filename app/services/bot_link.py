"""One ``getMe`` check of a bot token, shared by the home page and both settings pages."""

from __future__ import annotations

import logging
from typing import Any

import aiohttp
import httpx
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramNetworkError,
    TelegramNotFound,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.utils.token import TokenValidationError

from app.services.link_errors import (
    SHOP_TELEGRAM_ERRORS,
    TELEGRAM_ERRORS,
    LinkFault,
    link_fault,
    telegram_fault_of_status,
)
from app.services.outbound_proxy import ProxyRoute, route_http_client
from app.services.redact import redact

logger = logging.getLogger(__name__)

SETTINGS_CHECK_TIMEOUT_SEC = 8.0
SHARED_TOKEN = "این توکن مال ربات اصلی است و برای فروشگاه کار نمی‌کند. توکن ربات خود فروشگاه را ثبت کنید."
TOKEN_NOT_SAVED = "ذخیرهٔ توکن کامل نشد و علتش مشخص نیست. دوباره تلاش کنید و اگر ماند، به مدیر پنل خبر دهید."
TOKEN_MISSING = "توکن ربات تنظیم نشده است. توکن را از BotFather بگیرید و ثبت کنید."
_LOGGED_REASON_LIMIT = 120


def _failed(fault: LinkFault) -> dict[str, Any]:
    return {"ok": False, "error": TELEGRAM_ERRORS[fault], "fault": fault.value, "username": None, "name": None}


def no_token_status() -> dict[str, Any]:
    return {"ok": False, "error": TOKEN_MISSING, "username": None, "name": None}


def _status_of(response: httpx.Response, data: object) -> int:
    """Telegram repeats the status in the body; a proxy page in between has only the HTTP one."""
    code = data.get("error_code") if isinstance(data, dict) else None
    return code if isinstance(code, int) else int(getattr(response, "status_code", 0) or 0)


async def read_bot_identity(client: httpx.AsyncClient, token: str) -> dict[str, Any]:
    """Who the token belongs to, or the reason it could not be read."""
    try:
        response = await client.get(f"https://api.telegram.org/bot{token}/getMe")
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        # The request URL carries the token, so only the error type is logged.
        logger.warning("Telegram getMe failed: %s", type(exc).__name__)
        return _failed(link_fault(exc))
    try:
        data = response.json()
    except ValueError:
        data = None
    me = data.get("result") if isinstance(data, dict) and data.get("ok") else None
    if isinstance(me, dict):
        return {"ok": True, "error": None, "username": me.get("username"), "name": me.get("first_name"), "id": me.get("id")}
    # Telegram's own description is provider text: it is logged, and staff read a fixed reason.
    status = _status_of(response, data)
    description = data.get("description") if isinstance(data, dict) else None
    logger.warning("Telegram getMe refused: status=%s %s", status, redact(description, limit=_LOGGED_REASON_LIMIT))
    return _failed(telegram_fault_of_status(status) if status else LinkFault.UNKNOWN)


def bot_api_fault(exc: BaseException) -> LinkFault | None:
    """The fault of a failed aiogram call; ``None`` for an error that did not come from Telegram."""
    if isinstance(exc, (TelegramUnauthorizedError, TelegramNotFound, TokenValidationError)):
        return LinkFault.LOGIN
    if isinstance(exc, TelegramServerError):
        return LinkFault.SERVER
    if not isinstance(exc, TelegramAPIError):
        return None
    if isinstance(exc, TelegramNetworkError):
        cause = exc.__cause__
        if isinstance(cause, aiohttp.ClientConnectorDNSError):
            return LinkFault.ADDRESS
        if isinstance(cause, aiohttp.ClientConnectorError):
            return LinkFault.REFUSED
        return link_fault(exc)
    return LinkFault.UNKNOWN


def shop_token_error(exc: BaseException) -> str:
    """Why a shop's new bot token was not saved."""
    fault = bot_api_fault(exc)
    return SHOP_TELEGRAM_ERRORS[fault] if fault else TOKEN_NOT_SAVED


def shop_bot_status(status: dict[str, Any]) -> dict[str, Any]:
    """The same status for a shop: a fault only the server's owner can fix names that person instead."""
    fault = status.get("fault")
    return {**status, "error": SHOP_TELEGRAM_ERRORS[LinkFault(fault)]} if fault else status


async def settings_bot_status(token: str) -> dict[str, Any]:
    """A fresh check for the settings pages, where the token may have been saved a moment ago."""
    token = (token or "").strip()
    if not token:
        return no_token_status()
    async with route_http_client(ProxyRoute.TELEGRAM, timeout=SETTINGS_CHECK_TIMEOUT_SEC) as client:
        return await read_bot_identity(client, token)
