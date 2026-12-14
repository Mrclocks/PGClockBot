"""TonPays PSP adapter — request, redirect, server-side verify (amounts in Toman).

TonPays merchant API:
  POST https://tonpays.online/api/v1/invoices/create   X-API-Key + JSON -> invoice_id
  GET  https://tonpays.online/i/{invoice_id}            browser checkout
  GET  https://tonpays.online/api/v1/invoices/check/{id} X-API-Key -> status/paid/request_amount

Documented at https://doc.tonpays.online/. ``order_id`` is our reference (unique, at most
20 characters); ``invoice_id`` is TonPays' own. ``request_amount`` is the amount we asked
for; ``final_amount`` adds a few toman so each card transfer is unique, so it never equals
the order amount and is not compared. The payment link comes from the create response:
``web_invoice_url`` when TonPays returns one, otherwise the Telegram ``invoice_url``.

Verify only succeeds when the provider explicitly confirms a completed, paid
invoice. The amount is always taken from the provider response, never from the
webhook body. Unknown / transport failures leave the settlement open for retry.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from app.services.payment_providers.base import CheckoutRequest, CheckoutResult, VerifyResult
from app.services.redact import redact
from app.services.outbound_proxy import ProxyRoute, route_http_client

logger = logging.getLogger(__name__)

MIN_AMOUNT_TOMAN = 1000
_HTTP_TIMEOUT = httpx.Timeout(20.0, connect=10.0)
_WEBHOOK_TOLERANCE_SECONDS = 300  # +/- 5 minutes replay window
_TONPAYS_HOST = "tonpays.online"
_API_BASE = f"https://{_TONPAYS_HOST}/api/v1/invoices"
# Only these provider statuses mean the money is actually settled.
_COMPLETED_STATUSES = frozenset({"completed"})
_ORDER_ID_MAX_LENGTH = 20
# Payment links TonPays hands out: its web page or its Telegram invoice bot.
_CHECKOUT_HOSTS = frozenset({_TONPAYS_HOST, f"pay.{_TONPAYS_HOST}"})
_TELEGRAM_HOST = "t.me"
_TELEGRAM_INVOICE_BOT_PATH = "/TonPaysInvoiceBot"

# Customer-safe messages (Persian; never leak provider details to the customer).
_CUSTOMER_UNAVAILABLE = "درگاه پرداخت در دسترس نیست؛ لطفاً بعداً تلاش کنید."
_CUSTOMER_REQUEST_FAILED = "درخواست پرداخت ناموفق بود؛ لطفاً مجدداً تلاش کنید."
_CUSTOMER_BAD_RESPONSE = "پاسخ نامعتبر از درگاه پرداخت دریافت شد."
_CUSTOMER_NETWORK = "خطای شبکه در ارتباط با درگاه پرداخت."
_CUSTOMER_NOT_PAID = "پرداخت تکمیل نشده است."
_CUSTOMER_WRONG_AMOUNT = "مبلغ پرداخت با مبلغ سفارش مطابقت ندارد."
_CUSTOMER_WRONG_INVOICE = "شناسه فاکتور با تسویه مطابقت ندارد."
_CUSTOMER_INVALID_SIGNATURE = "امضای وب\u200cهوک نامعتبر است."
_CUSTOMER_INVALID_PAYLOAD = "بدنه وب\u200cهوک نامعتبر است."

_body_limit = 300
_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = route_http_client(ProxyRoute.PAYMENT, timeout=_HTTP_TIMEOUT)
    return _client


async def close_client() -> None:
    """Close the shared HTTP client; call during application shutdown."""
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None


def _snippet(text: object, *, limit: int = _body_limit, secrets: tuple[str, ...] = ()) -> str:
    raw = "" if text is None else str(text)
    raw = re.sub(r"<[^>]+>", "", raw)
    for secret in secrets:
        value = (secret or "").strip()
        if len(value) >= 4:
            raw = raw.replace(value, "<redacted>")
    return redact(raw, limit=limit)


def _response_snippet(resp: httpx.Response, *, secrets: tuple[str, ...] = ()) -> str:
    try:
        text = resp.text
    except Exception:  # pragma: no cover - defensive only
        text = ""
    return _snippet(text or "", secrets=secrets)


def _log_failed(phase: str, resp: httpx.Response, *, secrets: tuple[str, ...] = ()) -> None:
    ctype = (resp.headers.get("content-type") or "").split(";")[0].strip()
    logger.warning(
        "tonpays %s failed status=%s content_type=%s body=%s",
        phase,
        resp.status_code,
        ctype or "-",
        _response_snippet(resp, secrets=secrets) or "-",
    )


def _safe_int(value: Any, *, field: str) -> int:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{field} must be an integer")
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(f"{field} must be an integer")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be an integer") from exc


def _as_paid(value: object) -> bool:
    """Normalize the provider's paid flag (bool, int or string) into a bool."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value == 1
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes"}
    return False


def _trusted_checkout_url(raw: object) -> str:
    """The URL when it is an https TonPays page or its Telegram invoice bot, else ""."""
    url = str(raw or "").strip()
    try:
        parts = urlparse(url)
    except ValueError:
        return ""
    if parts.scheme != "https" or parts.username or parts.password or parts.port not in (None, 443):
        return ""
    host = (parts.hostname or "").rstrip(".").lower()
    if host in _CHECKOUT_HOSTS:
        return url
    if host == _TELEGRAM_HOST and parts.path == _TELEGRAM_INVOICE_BOT_PATH:
        return url
    return ""


def _verify_signature(secret: str, body: bytes, signature: str) -> bool:
    """Verify X-TonPays-Signature: t=<unix>,v1=<hmac_sha256_hex>."""
    if not secret or not signature:
        return False
    m = re.fullmatch(r"t=(\d+),v1=([0-9a-fA-F]+)", signature.strip())
    if not m:
        return False
    timestamp = int(m.group(1))
    expected = m.group(2).lower()
    now = int(time.time())
    if abs(now - timestamp) > _WEBHOOK_TOLERANCE_SECONDS:
        return False
    computed = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(computed, expected)


class TonPaysAdapter:
    """TonPays PSP adapter."""

    name = "tonpays"

    def __init__(self, *, api_key: str, webhook_secret: str = "") -> None:
        self.api_key = (api_key or "").strip()
        self.webhook_secret = (webhook_secret or "").strip()

    def _secrets(self, *extra: str) -> tuple[str, ...]:
        return (self.api_key, self.webhook_secret, *(s for s in extra if s))

    @staticmethod
    def _headers(api_key: str) -> dict[str, str]:
        return {"X-API-Key": api_key, "Content-Type": "application/json"}

    @staticmethod
    def _check_url(invoice_ref: str) -> str:
        safe_ref = quote(str(invoice_ref), safe="")
        return f"{_API_BASE}/check/{safe_ref}"

    async def create_checkout(self, req: CheckoutRequest) -> CheckoutResult:
        if not self.api_key:
            logger.warning("tonpays create refused: api key missing")
            raise ValueError(_CUSTOMER_UNAVAILABLE)
        amount = _safe_int(req.amount, field="amount")
        if amount < MIN_AMOUNT_TOMAN:
            raise ValueError(_CUSTOMER_REQUEST_FAILED)
        settlement_id = _safe_int(req.settlement_id, field="settlement_id")
        if settlement_id <= 0:
            raise ValueError(_CUSTOMER_REQUEST_FAILED)

        callback = (req.callback_url or "").strip()
        try:
            parts = urlparse(callback)
        except ValueError as exc:
            raise ValueError(_CUSTOMER_REQUEST_FAILED) from exc
        if parts.scheme != "https" or not parts.netloc or parts.username or parts.password:
            logger.warning("tonpays create refused: invalid callback url")
            raise ValueError(_CUSTOMER_UNAVAILABLE)

        # A fresh merchant reference per attempt: a retry reuses the settlement row,
        # and the gateway may refuse an order id it has already seen.
        # TonPays caps order_id at 20 characters; keep the random tail if an id is that long.
        merchant_ref = f"{settlement_id}-{secrets.token_hex(4)}"[-_ORDER_ID_MAX_LENGTH:]

        payload = {
            "amount": amount,
            "order_id": merchant_ref,
            "callback_url": callback,
        }
        try:
            resp = await _http().post(
                f"{_API_BASE}/create",
                json=payload,
                headers=self._headers(self.api_key),
            )
        except httpx.HTTPError as exc:
            logger.warning("tonpays request network error: %s", _snippet(str(exc), secrets=self._secrets()))
            raise ValueError(_CUSTOMER_NETWORK) from exc
        if resp.status_code >= 400:
            _log_failed("create", resp, secrets=self._secrets())
            raise ValueError(_CUSTOMER_REQUEST_FAILED)
        try:
            data = resp.json() if resp.content else {}
        except ValueError:
            _log_failed("create", resp, secrets=self._secrets())
            raise ValueError(_CUSTOMER_BAD_RESPONSE) from None
        if not isinstance(data, dict):
            raise ValueError(_CUSTOMER_BAD_RESPONSE)

        result = data.get("data") if isinstance(data.get("data"), dict) else data
        provider_ref = str(result.get("invoice_id") or "").strip()
        if not provider_ref:
            logger.warning("tonpays create: missing invoice id")
            raise ValueError(_CUSTOMER_REQUEST_FAILED)
        checkout_url = _trusted_checkout_url(result.get("web_invoice_url")) or _trusted_checkout_url(
            result.get("invoice_url")
        )
        if not checkout_url:
            logger.warning("tonpays create: no trusted payment link invoice=%s", provider_ref)
            raise ValueError(_CUSTOMER_REQUEST_FAILED)
        # Store only safe, needed fields — never the whole raw provider response.
        safe_raw = {
            "merchant_ref": merchant_ref,  # Our unique merchant reference for idempotent retries
            "amount": amount,
            "status": str(result.get("status") or "").strip()[:32],
        }
        return CheckoutResult(
            external_ref=provider_ref,
            checkout_url=checkout_url,
            raw=safe_raw,
        )

    async def verify(
        self,
        *,
        external_ref: str,
        amount: int,
        callback_params: dict[str, Any],
        expected_invoice_id: str | int | None = None,
    ) -> VerifyResult:
        invoice_ref = (external_ref or "").strip()
        if not invoice_ref:
            return VerifyResult(ok=False, external_ref="", message=_CUSTOMER_REQUEST_FAILED)
        if not self.api_key:
            return VerifyResult(ok=False, external_ref=invoice_ref, message=_CUSTOMER_UNAVAILABLE)
        try:
            expected_amount = _safe_int(amount, field="amount")
        except ValueError:
            return VerifyResult(ok=False, external_ref=invoice_ref, message=_CUSTOMER_REQUEST_FAILED)

        try:
            resp = await _http().get(
                self._check_url(invoice_ref),
                headers=self._headers(self.api_key),
            )
        except httpx.HTTPError as exc:
            logger.warning(
                "tonpays verify network error: %s",
                _snippet(str(exc), secrets=self._secrets()),
                extra={"provider": "tonpays", "event": "verify_network_error", "error": str(exc)[:200]},
            )
            return VerifyResult(ok=False, external_ref=invoice_ref, message=_CUSTOMER_NETWORK)
        if resp.status_code >= 400:
            _log_failed("verify", resp, secrets=self._secrets())
            return VerifyResult(ok=False, external_ref=invoice_ref, message=_CUSTOMER_REQUEST_FAILED)
        try:
            data = resp.json() if resp.content else {}
        except ValueError:
            return VerifyResult(ok=False, external_ref=invoice_ref, message=_CUSTOMER_BAD_RESPONSE)
        if not isinstance(data, dict):
            return VerifyResult(ok=False, external_ref=invoice_ref, message=_CUSTOMER_BAD_RESPONSE)

        result = data.get("data") if isinstance(data.get("data"), dict) else data
        status = str(result.get("status") or "").strip().lower()
        paid = _as_paid(result.get("paid"))

        # CRITICAL: "success" on the check request only means the lookup worked.
        # Only an explicit completed + paid invoice counts as money received.
        if status not in _COMPLETED_STATUSES or not paid:
            logger.info("tonpays verify not paid invoice=%s status=%s paid=%s", invoice_ref, status, paid)
            # Never mark as review: the payer may still be completing payment
            # and the poller will re-verify. Keep it retryable (AWAITING).
            return VerifyResult(
                ok=False,
                external_ref=invoice_ref,
                message=_CUSTOMER_NOT_PAID,
            )

        # request_amount is the order amount we sent; final_amount carries TonPays' unique
        # extra toman, so comparing it would send every paid invoice to review.
        paid_raw = result.get("request_amount")
        if paid_raw is None:
            return VerifyResult(ok=False, external_ref=invoice_ref, message=_CUSTOMER_BAD_RESPONSE)
        try:
            paid_amount = _safe_int(paid_raw, field="request_amount")
        except ValueError:
            return VerifyResult(ok=False, external_ref=invoice_ref, message=_CUSTOMER_BAD_RESPONSE)
        if paid_amount != expected_amount:
            logger.warning(
                "tonpays verify amount mismatch invoice=%s expected=%s paid=%s",
                invoice_ref,
                expected_amount,
                paid_amount,
            )
            return VerifyResult(
                ok=False,
                external_ref=invoice_ref,
                amount=paid_amount,
                message=_CUSTOMER_WRONG_AMOUNT,
                review_reason="amount_mismatch",
            )

        # The check response echoes our merchant_ref in 'order_id'.
        # Compare that with our stored merchant_ref (passed as expected_invoice_id).
        echoed = result.get("order_id")
        if expected_invoice_id is not None:
            expected = str(expected_invoice_id).strip()
            got = str(echoed or "").strip()
            if got and got != expected:
                logger.warning(
                    "tonpays verify merchant_ref mismatch invoice=%s expected=%s got=%s",
                    invoice_ref,
                    expected,
                    got,
                )
                return VerifyResult(
                    ok=False,
                    external_ref=invoice_ref,
                    amount=paid_amount,
                    message=_CUSTOMER_WRONG_INVOICE,
                    review_reason="invoice_mismatch",
                )

        reference = str(result.get("reference") or result.get("tracking_id") or "").strip()
        return VerifyResult(
            ok=True,
            external_ref=invoice_ref,
            amount=paid_amount,
            message="verified",
            reference=reference,
            paid_at=str(result.get("paid_at") or "").strip(),
        )

    async def verify_webhook(self, *, body: bytes, signature: str) -> VerifyResult | None:
        """Verify a TonPays webhook signature and payload.

        Returns None when:
          - no secret is configured (verification skipped), or
          - signature is valid (caller will re-verify via verify() for amount/invoice).
        Returns a failed VerifyResult for an invalid signature or bad payload.
        Never returns ok=True with amount=None - amount verification is done only in verify()
        via server-to-server API call, same as Zarinpal and SunPay.
        """
        if not self.webhook_secret:
            return None
        if not _verify_signature(self.webhook_secret, body, signature):
            logger.warning("tonpays webhook signature verification failed")
            return VerifyResult(ok=False, external_ref="", message=_CUSTOMER_INVALID_SIGNATURE)
        try:
            json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return VerifyResult(ok=False, external_ref="", message=_CUSTOMER_INVALID_PAYLOAD)
        # Valid signature + valid JSON -> proceed to verify() for server-to-server amount/invoice check
        return None


async def verify_tonpays_webhook(
    *,
    api_key: str,
    webhook_secret: str,
    body: bytes,
    signature: str,
) -> VerifyResult | None:
    """Module-level webhook verification used by the settlement route and tests."""
    adapter = TonPaysAdapter(api_key=api_key, webhook_secret=webhook_secret)
    return await adapter.verify_webhook(body=body, signature=signature)

