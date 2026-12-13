"""Error pages for bot customers, kept apart from the seller panel's error pages.

Payment returns and the Mini App are served from the same host as the seller panel.
An error there must never show a customer the panel's sign-in or sign-out links, its
brand or its version: only a safe message, a reference for support, and a way back to
Telegram.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Request
from starlette.responses import Response

from app.api.status_render import render_status_page
from app.py_compat import StrEnum

PANEL_SESSION_COOKIE = "session"

# Pages a customer opens from the bot. They always get the customer page, even in a
# browser that also holds a panel session (a seller testing their own checkout).
CUSTOMER_PATH_PREFIXES: tuple[str, ...] = ("/payments/settlement/", "/miniapp")
PAYMENT_PATH_PREFIX = "/payments/settlement/"

# Where a signed-out seller lands; these keep the panel page and its sign-in link.
PANEL_ENTRY_PATHS = frozenset({"/", "/login", "/logout", "/setup", "/security"})
PANEL_ENTRY_PREFIXES: tuple[str, ...] = ("/setup/",)

CUSTOMER_FOOTER = "برای ادامه به ربات تلگرام برگردید."
BOT_RETURN_LABEL = "بازگشت به ربات"
CLOSE_LABEL = "بستن"


class ErrorAudience(StrEnum):
    PANEL = "panel"
    CUSTOMER = "customer"


@dataclass(frozen=True, slots=True)
class CustomerErrorText:
    title: str
    message: str
    tone: str
    watermark: str


_NOT_FOUND = CustomerErrorText(
    title="این صفحه پیدا نشد",
    message="لینک ناقص است یا دیگر معتبر نیست. به ربات برگردید و دوباره از همان‌جا اقدام کنید.",
    tone="404",
    watermark="404",
)
_FORBIDDEN = CustomerErrorText(
    title="این صفحه برای شما باز نمی‌شود",
    message="به ربات برگردید و از همان‌جا ادامه دهید.",
    tone="403",
    watermark="403",
)
_CLIENT_ERROR = CustomerErrorText(
    title="این درخواست انجام نشد",
    message="به ربات برگردید و دوباره تلاش کنید.",
    tone="error",
    watermark="!",
)
_SERVER_ERROR = CustomerErrorText(
    title="مشکلی پیش آمد",
    message="چند لحظه دیگر دوباره تلاش کنید یا به ربات برگردید.",
    tone="500",
    watermark="500",
)
# A payment page that failed may sit after a real charge: reassure instead of alarming,
# because the settlement poller re-verifies open payments with the gateway on its own.
PAYMENT_TRACKING = CustomerErrorText(
    title="پرداخت در حال پیگیری است",
    message=(
        "اگر مبلغ از حساب شما کم شده نگران نباشید؛ نتیجه خودکار در ربات اعلام می‌شود. "
        "اگر تا یک ساعت خبری نشد، کد پیگیری را برای پشتیبانی بفرستید."
    ),
    tone="warn",
    watermark="!",
)


def is_customer_path(path: str) -> bool:
    return path.startswith(CUSTOMER_PATH_PREFIXES)


def error_audience(path: str, *, has_panel_session: bool) -> ErrorAudience:
    """Who will read an error page for ``path``.

    Anyone without a panel session is treated as a customer, so a customer page that
    is not on the list above still never advertises the panel.
    """
    if is_customer_path(path):
        return ErrorAudience.CUSTOMER
    if has_panel_session:
        return ErrorAudience.PANEL
    if path in PANEL_ENTRY_PATHS or path.startswith(PANEL_ENTRY_PREFIXES):
        return ErrorAudience.PANEL
    return ErrorAudience.CUSTOMER


def request_error_audience(request: Request) -> ErrorAudience:
    return error_audience(
        request.url.path,
        has_panel_session=bool(request.cookies.get(PANEL_SESSION_COOKIE)),
    )


def customer_error_text(status_code: int, *, path: str) -> CustomerErrorText:
    if status_code >= 500:
        return PAYMENT_TRACKING if path.startswith(PAYMENT_PATH_PREFIX) else _SERVER_ERROR
    if status_code == 404:
        return _NOT_FOUND
    if status_code in {401, 403}:
        return _FORBIDDEN
    return _CLIENT_ERROR


def render_customer_error(
    request: Request,
    *,
    status_code: int,
    ref: str | None = None,
    text: CustomerErrorText | None = None,
    bot_href: str = "",
    bot_https_href: str = "",
) -> Response:
    """Status card in the panel's design language, with only customer actions.

    With a known shop bot the action returns to it; otherwise the page offers to
    close itself (the Telegram in-app browser or Mini App sheet).
    """
    chosen = text or customer_error_text(status_code, path=request.url.path)
    return render_status_page(
        request,
        kind=chosen.tone,
        title=chosen.title,
        message=chosen.message,
        http_status=status_code,
        watermark=chosen.watermark,
        kicker="",
        ref=ref,
        primary_href=bot_href or None,
        primary_label=BOT_RETURN_LABEL if bot_href else "",
        primary_fallback_href=bot_https_href or None,
        secondary_href=None,
        footer=CUSTOMER_FOOTER,
        show_close_button=not bot_href,
        close_button_label=CLOSE_LABEL,
        audience=ErrorAudience.CUSTOMER.value,
    )
