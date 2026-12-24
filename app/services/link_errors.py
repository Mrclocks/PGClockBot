"""Why Telegram or PasarGuard did not answer, told to staff as: what happened, why, what to do.

A failed check is sorted into one ``LinkFault`` from the exception type or the HTTP status only. The exception text
is never read into a message: a request URL carries the bot token and a panel error may name an internal address.
"""

from __future__ import annotations

from collections.abc import Iterator
from http import HTTPStatus

import httpx

from app.py_compat import StrEnum
from app.services.pg_link_health import failure_kind, latest_failure_kind
from app.services.pg_read_resilience import PgReadUnavailable
from app.services.security_policy import UnsafePgUrlError


class LinkFault(StrEnum):
    TIMEOUT = "timeout"
    ADDRESS = "address"  # the name does not resolve
    REFUSED = "refused"  # the name resolves, the connection does not open
    LOGIN = "login"  # the token, password or key was rejected
    SERVER = "server"  # the other side answered with its own error
    UNKNOWN = "unknown"


# Causes of ``pg_link_health.failure_kind`` that say something staff can act on.
_KIND_FAULTS = {
    "timeout": LinkFault.TIMEOUT,
    "dns": LinkFault.ADDRESS,
    "connect": LinkFault.REFUSED,
    "auth": LinkFault.LOGIN,
    "gateway": LinkFault.SERVER,
    "server_error": LinkFault.SERVER,
}

TELEGRAM_ERRORS = {
    LinkFault.TIMEOUT: "تلگرام به‌موقع جواب نداد. اینترنت سرور یا «پروکسی خروجی» را بررسی کنید.",
    LinkFault.ADDRESS: "آدرس تلگرام پیدا نشد، چون DNS سرور جواب نداد. DNS یا «پروکسی خروجی» را بررسی کنید.",
    LinkFault.REFUSED: "سرور به تلگرام وصل نشد، چون راه ارتباط بسته است. «پروکسی خروجی» را تنظیم کنید.",
    LinkFault.LOGIN: "تلگرام توکن ربات را رد کرد، چون اشتباه یا باطل شده است. توکن تازه را از BotFather بگیرید.",
    LinkFault.SERVER: "تلگرام خطای سرور داد و مشکل از خود تلگرام است. چند دقیقه بعد دوباره بررسی کنید.",
    LinkFault.UNKNOWN: "ارتباط با تلگرام قطع شد و علتش مشخص نیست. دوباره بررسی کنید و اگر ماند، «سلامت سیستم» را ببینید.",
}

# A shop cannot change the server, so the next step is the person who can.
_SHOP_NEXT_STEP = "کمی بعد دوباره بررسی کنید و اگر ماند، به مدیر پنل خبر دهید."
SHOP_TELEGRAM_ERRORS = TELEGRAM_ERRORS | {
    LinkFault.TIMEOUT: f"تلگرام به‌موقع جواب نداد. {_SHOP_NEXT_STEP}",
    LinkFault.ADDRESS: f"آدرس تلگرام از سرور پیدا نشد. {_SHOP_NEXT_STEP}",
    LinkFault.REFUSED: f"سرور به تلگرام وصل نشد، چون راه ارتباط بسته است. {_SHOP_NEXT_STEP}",
    LinkFault.UNKNOWN: f"ارتباط با تلگرام قطع شد و علتش مشخص نیست. {_SHOP_NEXT_STEP}",
}

PASARGUARD_ERRORS = {
    LinkFault.TIMEOUT: "پاسارگارد به‌موقع جواب نداد. روشن بودن سرور پاسارگارد و شبکه را بررسی کنید.",
    LinkFault.ADDRESS: "آدرس پاسارگارد پیدا نشد. آدرس پنل را در «اتصال ربات و پاسارگارد» بررسی کنید.",
    LinkFault.REFUSED: "پاسارگارد اتصال را نپذیرفت، چون سرویس خاموش یا پورت بسته است. سرویس و پورت را بررسی کنید.",
    LinkFault.LOGIN: "پاسارگارد ورود را رد کرد، چون نام کاربری، رمز یا کلید API درست نیست. ورود را دوباره ثبت کنید.",
    LinkFault.SERVER: "پاسارگارد خطای سرور داد. وضعیت و لاگ سرویس پاسارگارد را ببینید.",
    LinkFault.UNKNOWN: "اتصال به پاسارگارد برقرار نشد و علتش مشخص نیست. دوباره تلاش کنید و اگر ماند، «سلامت سیستم» را ببینید.",
}


def _causes(exc: BaseException) -> Iterator[BaseException]:
    """The exception and what it was raised from, nearest first."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)


def fault_of_kind(kind: str | None) -> LinkFault:
    """The fault of a ``pg_link_health`` failure kind."""
    return _KIND_FAULTS.get(kind or "", LinkFault.UNKNOWN)


def fault_of_status(status_code: int) -> LinkFault:
    """The fault an HTTP answer stands for; a refusal that is not about the login stays unknown."""
    return fault_of_kind(failure_kind(status_code=status_code))


def link_fault(exc: BaseException) -> LinkFault:
    """The most telling fault along the exception's causes."""
    for cause in _causes(exc):
        status = getattr(cause, "status_code", None)
        if isinstance(status, int):
            return fault_of_status(status)
        if isinstance(cause, UnsafePgUrlError):
            return LinkFault.ADDRESS
        if isinstance(cause, httpx.ProxyError):
            return LinkFault.REFUSED
        if isinstance(cause, (httpx.TransportError, TimeoutError)):
            return fault_of_kind(failure_kind(cause))
    if isinstance(exc, PgReadUnavailable):
        # Refused without a request because reads are paused: the pause has the reason.
        return fault_of_kind(latest_failure_kind())
    return LinkFault.UNKNOWN


def telegram_fault_of_status(status_code: int) -> LinkFault:
    """Telegram answers 404 for a token it cannot read, as it answers 401 for one it knows no longer."""
    if status_code == HTTPStatus.NOT_FOUND:
        return LinkFault.LOGIN
    return fault_of_status(status_code)


def pasarguard_error_text(exc: BaseException) -> str:
    """What staff read when a PasarGuard check failed."""
    return PASARGUARD_ERRORS[link_fault(exc)]
