"""CardPay HTTP client: a shop's own self-hosted card-to-card gateway.

CardPay (an MIT-licensed PHP app the shop installs on its own server) gives each payment
a unique Rial amount, matches the bank's deposit SMS against it and reports the result.
The shop's server address is entered by the shop, so it is checked like any operator URL:
https on the default port, a public name, and its current DNS answer must be public.

Requests are signed with the Application's secret (``X-CardPay-*`` headers, HMAC-SHA256 over
method, app-relative path, raw query, body hash, timestamp and a one-time nonce). Webhooks are
signed over the raw body with the same secret; payment truth still comes from a signed status
read, never from the webhook body.

Every call ends in one of three ways, and callers must keep them apart:
  - a result;
  - ``CardPayRejected``: CardPay answered and refused (bad key, validation, unknown payment);
    nothing was created, so the caller may give up;
  - ``CardPayUnreachable``: no usable answer (network, timeout, 5xx, rate limit, non-JSON,
    a create still in progress); the payment may exist, so the caller must keep its saved
    request and retry it unchanged.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.services.numbers import normalize_number_text
from app.services.outbound_proxy import ProxyRoute, route_http_client
from app.services.url_safety import UnsafeUrlError, ensure_host_resolves_public, validate_public_https_url

logger = logging.getLogger(__name__)

PROVIDER_NAME = "cardpay"
PROJECT_URL = "https://github.com/imehdiha/cardpay"

SETUP_HELP_HTML = (
    f"پروژه: <code>{PROJECT_URL}</code>\n"
    "<b>آموزش کوتاه</b>\n"
    "۱) CardPay را روی هاست خودتان با https نصب کنید\n"
    "۲) کارت مقصد و الگوی پیامک بانک را در پنل CardPay بسازید و تست کنید\n"
    "۳) گوشی دریافت‌کنندهٔ پیامک را وصل کنید و فقط پیامک‌های فرستندهٔ رسمی بانک را بفرستید\n"
    "۴) یک Application بسازید، دامنهٔ پنل ربات را در دامنه‌های مجاز آن بگذارید "
    "و Public key و Secret را اینجا وارد کنید\n"
    "۵) آدرس CardPay را وارد و روش را روشن کنید\n\n"
    "تأیید و تحویل در ربات فقط با استعلام امضاشده از API است. "
    "پرداخت «نیاز به بررسی» را در پنل CardPay تأیید کنید؛ ربات خودش تحویل می‌دهد.\n"
    "⚠️ هر کس بتواند پیامک واریز جعلی به گوشی دریافت‌کننده برساند، می‌تواند پرداخت را تأیید کند؛ "
    "الگوی فرستنده را در CardPay و Automation گوشی محدود کنید."
)

STATUS_PENDING = "pending"
STATUS_PAID = "paid"
STATUS_EXPIRED = "expired"
STATUS_CANCELED = "canceled"
STATUS_MANUAL_REVIEW = "manual_review"
STATUS_REJECTED = "rejected"
STATUSES = frozenset(
    {STATUS_PENDING, STATUS_PAID, STATUS_EXPIRED, STATUS_CANCELED, STATUS_MANUAL_REVIEW, STATUS_REJECTED}
)

# CardPay adds a token of at most three digits to the amount to make it unique.
MAX_TOKEN = 999
MIN_RIAL = 10_000
MAX_RIAL = 100_000_000_000
MAX_EXTERNAL_ORDER_ID = 64
MAX_DESCRIPTION = 255
MAX_URL = 2048
MAX_CREDENTIAL = 190
MIN_CREDENTIAL = 8
MIN_IDEMPOTENCY_KEY = 8
MAX_IDEMPOTENCY_KEY = 190
MAX_CODE = 40
MAX_REASON = 300
MAX_BANK_CARD_ID = 2_147_483_647
PAYMENT_ID_PATTERN = re.compile(r"^PAY_[A-Za-z0-9_-]{8,64}$")

API_PAYMENTS_PATH = "/api/v1/payments"
SIGNATURE_HEADER = "x-cardpay-signature"

_TIMEOUT = httpx.Timeout(15.0, connect=8.0)
# 408 and 429 mean "not processed yet, try again"; every other 4xx is a final refusal.
_RETRYABLE_4XX = frozenset({408, 429})
# A create with this key is still running inside CardPay: the same request must be replayed.
_IN_PROGRESS_CODE = "idempotency_in_progress"
IDEMPOTENCY_CONFLICT_CODE = "idempotency_conflict"
NOT_FOUND_CODE = "payment_not_found"

# CardPay's error ``code`` values, shown as fixed texts; its ``message`` is only logged.
_ERROR_TEXTS = {
    "invalid_api_key": "کلید API درگاه CardPay نامعتبر است.",
    "invalid_signature": "امضای درخواست CardPay پذیرفته نشد؛ Secret و ساعت سرور را بررسی کنید.",
    "invalid_bank_card": "کارت مقصد CardPay غیرفعال یا نامعتبر است.",
    "token_pool_exhausted": "درگاه CardPay برای این مبلغ ظرفیت آزاد ندارد؛ چند دقیقهٔ دیگر دوباره امتحان کنید.",
    NOT_FOUND_CODE: "پرداخت در CardPay پیدا نشد.",
}
REJECTED_TEXT = "درگاه CardPay این پرداخت را نپذیرفت."
UNREACHABLE_TEXT = "ارتباط با درگاه CardPay برقرار نشد؛ چند لحظهٔ دیگر دوباره امتحان کنید."
BASE_URL_INVALID = "آدرس CardPay باید یک آدرس https عمومی روی پورت پیش‌فرض باشد، مثل https://pay.example.com"

_client: httpx.AsyncClient | None = None


class CardPayError(ValueError):
    """Base of the client's errors; ``str()`` is always a fixed, customer-safe text."""


class CardPayRejected(CardPayError):
    """CardPay answered with a final refusal; nothing was created or changed.

    ``reason`` is CardPay's own short explanation for the shop's staff (plain text, never
    shown to customers); ``str()`` stays the fixed customer text.
    """

    def __init__(self, message: str, *, status_code: int, code: str = "", reason: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.reason = reason


class CardPayUnreachable(CardPayError):
    """No usable answer: the request may or may not have taken effect."""


@dataclass(frozen=True, slots=True, repr=False)
class CardPayCredentials:
    """One shop's CardPay Application; the secret is never logged or shown."""

    base_url: str
    api_key: str
    secret: str
    bank_card_id: int | None = None

    def __repr__(self) -> str:
        return f"CardPayCredentials(base_url={self.base_url!r})"


@dataclass(frozen=True, slots=True)
class CardPayPaymentRequest:
    """The exact body of one create call; a retry must send it again unchanged."""

    amount_rial: int
    external_order_id: str
    description: str
    return_url: str
    callback_url: str
    idempotency_key: str
    bank_card_id: int | None = None

    def body(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "amount": self.amount_rial,
            "currency": "IRR",
            "external_order_id": self.external_order_id,
            "description": self.description,
            "return_url": self.return_url,
            "callback_url": self.callback_url,
        }
        if self.bank_card_id is not None:
            data["bank_card_id"] = self.bank_card_id
        return data

    def to_dict(self) -> dict[str, Any]:
        return {**self.body(), "idempotency_key": self.idempotency_key}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CardPayPaymentRequest:
        card = data.get("bank_card_id")
        return cls(
            amount_rial=int(data["amount"]),
            external_order_id=str(data["external_order_id"]),
            description=str(data["description"]),
            return_url=str(data["return_url"]),
            callback_url=str(data["callback_url"]),
            idempotency_key=str(data["idempotency_key"]),
            bank_card_id=int(card) if card is not None else None,
        )


@dataclass(frozen=True, slots=True)
class CardPayPayment:
    """A payment as CardPay reports it, from create or from a status read."""

    payment_id: str
    status: str
    original_amount: int | None
    payable_amount: int | None
    token: int | None
    currency: str
    payment_url: str = ""
    expires_at: str = ""


# --- Validation -----------------------------------------------------------------------


def normalize_base_url(raw: object) -> str:
    """The shop's CardPay address without a trailing slash; ``ValueError`` when it is unsafe.

    A sub-folder install (``https://host/cardpay``) is allowed; a query, fragment, other
    port or private host is not.
    """
    text = str(raw or "").strip().rstrip("/")
    try:
        url, _host = validate_public_https_url(text)
    except UnsafeUrlError as exc:
        raise ValueError(BASE_URL_INVALID) from exc
    parts = urlsplit(url)
    if parts.query or parts.fragment or "/api/" in f"{parts.path}/":
        raise ValueError(BASE_URL_INVALID)
    return url


def parse_bank_card_id(raw: object) -> int | None:
    """The optional destination card id; empty means the Application's default card."""
    text = str(raw if raw is not None else "").strip()
    if not text:
        return None
    if not text.isdigit():
        raise ValueError("شناسهٔ کارت CardPay باید یک عدد مثبت باشد")
    value = int(text)
    if value < 1 or value > MAX_BANK_CARD_ID:
        raise ValueError("شناسهٔ کارت CardPay باید یک عدد مثبت باشد")
    return value


def normalize_bank_card_text(raw: str) -> str:
    """A typed card id as stored: digits, or empty («-» or «۰» also clear it) for the default card."""
    text = normalize_number_text(str(raw or "")).strip()
    if text in {"", "-", "0"}:
        return ""
    return str(parse_bank_card_id(text))


def credentials_from(*, base_url: object, api_key: object, secret: object, bank_card_id: object) -> CardPayCredentials:
    """Checked credentials of one shop; ``ValueError`` names the first missing or bad field."""
    url = normalize_base_url(base_url)
    key = str(api_key or "").strip()
    sec = str(secret or "").strip()
    if not MIN_CREDENTIAL <= len(key) <= MAX_CREDENTIAL:
        raise ValueError("Public key درگاه CardPay تنظیم نشده")
    if not MIN_CREDENTIAL <= len(sec) <= MAX_CREDENTIAL:
        raise ValueError("Secret درگاه CardPay تنظیم نشده")
    return CardPayCredentials(base_url=url, api_key=key, secret=sec, bank_card_id=parse_bank_card_id(bank_card_id))


def toman_to_rial(amount_toman: int) -> int:
    """Catalog amounts are Toman; CardPay works in Rial, the unit of bank deposit SMS."""
    if isinstance(amount_toman, bool) or not isinstance(amount_toman, int):
        raise ValueError("مبلغ نامعتبر")
    rial = amount_toman * 10
    if rial < MIN_RIAL:
        raise ValueError("مبلغ کمتر از حداقل درگاه CardPay است")
    if rial > MAX_RIAL:
        raise ValueError("مبلغ بیشتر از سقف درگاه CardPay است")
    return rial


def build_payment_request(
    *,
    amount_toman: int,
    external_order_id: str,
    description: str,
    return_url: str,
    callback_url: str,
    idempotency_key: str,
    bank_card_id: int | None,
) -> CardPayPaymentRequest:
    """Validate and clamp a create request to CardPay's limits."""
    if not callback_url.startswith("https://") or not return_url.startswith("https://"):
        raise ValueError("آدرس بازگشت درگاه باید https باشد")
    if len(callback_url) > MAX_URL or len(return_url) > MAX_URL:
        raise ValueError("آدرس بازگشت درگاه بیش از حد طولانی است")
    if not MIN_IDEMPOTENCY_KEY <= len(idempotency_key) <= MAX_IDEMPOTENCY_KEY:
        raise ValueError("کلید یکتای درخواست نامعتبر است")
    return CardPayPaymentRequest(
        amount_rial=toman_to_rial(amount_toman),
        external_order_id=str(external_order_id)[:MAX_EXTERNAL_ORDER_ID],
        description=(description or "")[:MAX_DESCRIPTION],
        return_url=return_url,
        callback_url=callback_url,
        idempotency_key=idempotency_key,
        bank_card_id=bank_card_id,
    )


def is_payment_id(value: object) -> bool:
    return isinstance(value, str) and bool(PAYMENT_ID_PATTERN.fullmatch(value))


# --- Signatures -----------------------------------------------------------------------


def canonical_request(*, method: str, path: str, raw_query: str, body: bytes, timestamp: str, nonce: str) -> str:
    """The string CardPay signs; ``path`` is app-relative (CardPay strips its install folder)."""
    return "\n".join(
        [method.upper(), path, raw_query, hashlib.sha256(body).hexdigest(), timestamp, nonce]
    )


def sign(secret: str, message: str | bytes) -> str:
    data = message.encode("utf-8") if isinstance(message, str) else message
    return hmac.new(secret.encode("utf-8"), data, hashlib.sha256).hexdigest()


def webhook_signature_valid(*, secret: str, body: bytes, signature: str | None) -> bool:
    """``X-CardPay-Signature`` is HMAC-SHA256 (hex) of the raw webhook body."""
    got = str(signature or "").strip().lower()
    if not secret or not got:
        return False
    return hmac.compare_digest(sign(secret, body), got)


def _signed_headers(
    creds: CardPayCredentials, *, method: str, path: str, body: bytes, idempotency_key: str | None = None
) -> dict[str, str]:
    timestamp = str(int(time.time()))
    nonce = secrets.token_hex(16)
    message = canonical_request(method=method, path=path, raw_query="", body=body, timestamp=timestamp, nonce=nonce)
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "X-CardPay-Key": creds.api_key,
        "X-CardPay-Timestamp": timestamp,
        "X-CardPay-Nonce": nonce,
        "X-CardPay-Signature": sign(creds.secret, message),
    }
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    return headers


# --- Transport ------------------------------------------------------------------------


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        # Redirects stay off: a redirect could lead the signed request to another host.
        _client = route_http_client(ProxyRoute.PAYMENT, timeout=_TIMEOUT, follow_redirects=False)
    return _client


def _plain(value: Any, limit: int) -> str:
    printable = "".join(ch if ch.isprintable() else " " for ch in str(value))
    return " ".join(printable.split())[:limit]


def _error_of(data: Any) -> tuple[str, str]:
    """(code, short reason) from CardPay's ``{"error": {"code", "message"}}`` envelope."""
    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict):
        return "", ""
    return _plain(error.get("code") or "", MAX_CODE), _plain(error.get("message") or "", MAX_REASON)


async def _call(
    creds: CardPayCredentials, method: str, path: str, *, body: bytes = b"", idempotency_key: str | None = None
) -> dict[str, Any]:
    """One signed request; the ``data`` object on 2xx, else ``CardPayRejected`` or ``CardPayUnreachable``."""
    host = urlsplit(creds.base_url).hostname or ""
    try:
        await ensure_host_resolves_public(host)
    except UnsafeUrlError:
        logger.warning("cardpay host refused: not a public address")
        raise CardPayRejected(BASE_URL_INVALID, status_code=0, code="unsafe_host") from None
    headers = _signed_headers(creds, method=method, path=path, body=body, idempotency_key=idempotency_key)
    try:
        resp = await _http().request(method, f"{creds.base_url}{path}", headers=headers, content=body)
    except httpx.HTTPError as exc:
        logger.warning("cardpay %s failed: %s", method, type(exc).__name__)
        raise CardPayUnreachable(UNREACHABLE_TEXT) from None
    try:
        data = resp.json() if resp.content else None
    except ValueError:
        data = None
    code, reason = _error_of(data)
    if resp.status_code >= 500 or resp.status_code in _RETRYABLE_4XX or code == _IN_PROGRESS_CODE:
        logger.warning("cardpay %s answered %s code=%s", method, resp.status_code, code)
        raise CardPayUnreachable(UNREACHABLE_TEXT)
    if resp.status_code >= 400:
        logger.warning("cardpay %s refused %s code=%s reason=%s", method, resp.status_code, code, reason)
        raise CardPayRejected(
            _ERROR_TEXTS.get(code, REJECTED_TEXT), status_code=resp.status_code, code=code, reason=reason
        )
    payload = data.get("data") if isinstance(data, dict) and data.get("success") is True else None
    if not isinstance(payload, dict) or 300 <= resp.status_code:
        logger.warning("cardpay %s answered %s without a usable JSON object", method, resp.status_code)
        raise CardPayUnreachable(UNREACHABLE_TEXT)
    return payload


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def payment_from(data: dict[str, Any]) -> CardPayPayment:
    """A ``CardPayPayment`` from a status/create ``data`` object or a webhook's ``payment``."""
    return CardPayPayment(
        payment_id=_plain(data.get("payment_id") or "", 80),
        status=_plain(data.get("status") or "", 32).lower(),
        original_amount=_int_or_none(data.get("original_amount")),
        payable_amount=_int_or_none(data.get("payable_amount")),
        token=_int_or_none(data.get("token")),
        currency=_plain(data.get("currency") or "", 8).upper(),
        payment_url=str(data.get("payment_url") or "").strip()[:MAX_URL],
        expires_at=_plain(data.get("expires_at") or "", 40),
    )


def _usable(payment: CardPayPayment) -> bool:
    return is_payment_id(payment.payment_id) and payment.status in STATUSES


async def create_payment(creds: CardPayCredentials, request: CardPayPaymentRequest) -> CardPayPayment:
    """``POST /api/v1/payments``; replaying the same key and body returns the same payment."""
    body = json.dumps(request.body(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    data = await _call(creds, "POST", API_PAYMENTS_PATH, body=body, idempotency_key=request.idempotency_key)
    payment = payment_from(data)
    if not _usable(payment) or not payment.payment_url.startswith("https://") or not payment.payable_amount:
        # A 2xx we cannot use: the payment exists remotely, so this is not a refusal.
        logger.warning("cardpay create answered an incomplete payment")
        raise CardPayUnreachable(UNREACHABLE_TEXT)
    return payment


async def get_payment(creds: CardPayCredentials, payment_id: str) -> CardPayPayment:
    """``POST /api/v1/payments/{id}/verify``; 404 also covers another Application's payment."""
    if not is_payment_id(payment_id):
        raise CardPayRejected("شناسهٔ پرداخت نامعتبر است", status_code=0, code=NOT_FOUND_CODE)
    payment = payment_from(await _call(creds, "POST", f"{API_PAYMENTS_PATH}/{payment_id}/verify"))
    if not _usable(payment) or payment.payment_id != payment_id:
        logger.warning("cardpay verify answered an unusable payment")
        raise CardPayUnreachable(UNREACHABLE_TEXT)
    return payment
