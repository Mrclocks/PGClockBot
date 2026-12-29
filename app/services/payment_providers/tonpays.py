"""TonPays hosted v2 invoices (IRR). Existing v1 invoices still verify in toman."""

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
from app.services.outbound_proxy import ProxyRoute, route_http_client

logger = logging.getLogger(__name__)

MIN_AMOUNT_TOMAN = 10_000
MAX_AMOUNT_TOMAN = 10_000_000
_INVOICES = "https://api.tonpays.org/api/v2/invoices/"
_HTTP_TIMEOUT = httpx.Timeout(20.0, connect=10.0)
_WEBHOOK_TOLERANCE_SECONDS = 300  # +/- 5 minutes replay window
_TONPAYS_HOST = "tonpays.online"
_API_BASE = f"https://{_TONPAYS_HOST}/api/v1/invoices"
# Only these provider statuses mean the money is actually settled.
_COMPLETED_STATUSES = frozenset({"completed"})
_ORDER_ID_MAX_LENGTH = 20
_CUSTOMER_UNAVAILABLE = "درگاه پرداخت در دسترس نیست؛ لطفاً بعداً تلاش کنید."
_CUSTOMER_REQUEST_FAILED = "درخواست پرداخت ناموفق بود؛ لطفاً مجدداً تلاش کنید."
_CUSTOMER_BAD_RESPONSE = "پاسخ نامعتبر از درگاه پرداخت دریافت شد."
_CUSTOMER_NETWORK = "خطای شبکه در ارتباط با درگاه پرداخت."
_CUSTOMER_NOT_PAID = "پرداخت تکمیل نشده است."
_CUSTOMER_WRONG_AMOUNT = "مبلغ پرداخت با مبلغ سفارش مطابقت ندارد."
_CUSTOMER_WRONG_INVOICE = "شناسه فاکتور با تسویه مطابقت ندارد."
_CUSTOMER_INVALID_SIGNATURE = "امضای وب\u200cهوک نامعتبر است."
_CUSTOMER_INVALID_PAYLOAD = "بدنه وب\u200cهوک نامعتبر است."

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


def _log_failed(phase: str, response: httpx.Response) -> None:
    # Provider messages and private checkout URLs must never reach application logs.
    try:
        body = response.json()
    except ValueError:
        body = {}
    code = body.get("code") if isinstance(body, dict) else None
    known = (
        "invalid_api_key",
        "not_authenticated",
        "merchant_not_approved",
        "merchant_suspended",
        "merchant_inactive",
        "account_banned",
        "validation_failed",
        "order_id_already_used",
        "amount_below_minimum",
        "amount_above_maximum",
        "invoice_creation_disabled",
        "payment_card_unavailable",
        "not_found",
        "rate_limited",
    )
    logger.warning(
        "TonPays %s failed HTTP %s code=%s", phase, response.status_code, code if code in known else "unknown"
    )


def _safe_int(value: Any, *, field: str) -> int:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{field} must be an integer")
    if isinstance(value, str) and not re.fullmatch(r"[0-9]+", value.strip()):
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


def _checkout_url(data: dict[str, Any], ref: str) -> str:
    web = data.get("web_invoice_url")
    if isinstance(web, str) and re.fullmatch(
        rf"https://pay\.tonpays\.org/i/{re.escape(ref)}\?t=[A-Za-z0-9._~%=-]+", web
    ):
        return web
    bot = data.get("bot_invoice_url")
    if bot == f"https://t.me/TonPaysInvoiceApp?start={ref}":
        return bot
    logger.warning("TonPays create: no trusted payment link matching invoice")
    raise ValueError(_CUSTOMER_BAD_RESPONSE)


def _v2_data(response: dict[str, Any]) -> dict[str, Any]:
    data = response.get("data")
    return data if response.get("success") is True and isinstance(data, dict) else {}


def _rial(data: dict[str, Any], field: str) -> int | None:
    try:
        return _safe_int(data.get(field), field=field)
    except ValueError:
        logger.warning("TonPays invalid integer field: %s", field)
        return None


def _matches_amount(data: dict[str, Any], toman: int) -> bool:
    return data.get("currency") == "IRR" and _rial(data, "amount") == toman * 10


def _verify_v2(data: dict[str, Any], ref: str, order: str | int | None, toman: int) -> VerifyResult:
    invoice = _v2_data(data)
    if not invoice.get("status"):
        logger.warning("TonPays verify: missing invoice status")
    if invoice.get("status") != "approved":
        return VerifyResult(False, ref, message=_CUSTOMER_NOT_PAID)
    if not order or invoice.get("order_id") != order or invoice.get("invoice_id") != ref:
        return VerifyResult(False, ref, message=_CUSTOMER_WRONG_INVOICE, review_reason="invoice_mismatch")
    paid = _rial(invoice, "paid_amount")
    final = _rial(invoice, "final_amount")
    if not _matches_amount(invoice, toman) or paid is None or final is None or not paid >= final >= toman * 10:
        return VerifyResult(False, ref, message=_CUSTOMER_WRONG_AMOUNT, review_reason="amount_mismatch")
    return VerifyResult(True, ref, amount=toman, reference=ref, message="verified")


def _create_payload(req: CheckoutRequest) -> dict[str, Any]:
    if req.currency != "IRT" or type(req.amount) is not int or not MIN_AMOUNT_TOMAN <= req.amount <= MAX_AMOUNT_TOMAN:
        raise ValueError("مبلغ تون‌پیز باید بین ۱۰٬۰۰۰ و ۱۰٬۰۰۰٬۰۰۰ تومان باشد.")
    if req.settlement_id <= 0:
        raise ValueError(_CUSTOMER_REQUEST_FAILED)
    for url, limit in ((req.callback_url, 200), (req.return_url or req.callback_url, 500)):
        parts = urlparse(url)
        if len(url) > limit or parts.scheme != "https" or not parts.hostname or "@" in parts.netloc:
            raise ValueError(_CUSTOMER_UNAVAILABLE)
    payload = {
        "amount": req.amount * 10,
        "order_id": f"{req.settlement_id}-{secrets.token_hex(4)}"[-_ORDER_ID_MAX_LENGTH:],
        "callback_url": req.callback_url,
        "return_url": req.return_url or req.callback_url,
    }
    buyer = str(req.metadata.get("telegram_id") or "")
    if re.fullmatch(r"[1-9][0-9]{2,63}", buyer):
        payload["payer"] = buyer
    return payload


def _verify_signature(secret: str, body: bytes, signature: str) -> bool:
    """Verify X-TonPays-Signature: t=<unix>,v1=<hmac_sha256_hex>."""
    if not secret or not signature:
        return False
    match = re.fullmatch(r"t=([0-9]{1,12})(?:,\s*v1=[0-9a-fA-F]{64}){1,2}", signature.strip())
    if not match or abs(time.time() - int(match[1])) > _WEBHOOK_TOLERANCE_SECONDS:
        return False
    computed = hmac.new(secret.encode(), f"{match[1]}.".encode() + body, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(computed, sig.lower()) for sig in re.findall(r"v1=([0-9a-fA-F]+)", signature))


class TonPaysAdapter:
    """TonPays PSP adapter."""

    name = "tonpays"

    def __init__(self, *, api_key: str, webhook_secret: str = "", legacy: bool = False) -> None:
        self.legacy = legacy
        self.api_key = (api_key or "").strip()
        self.webhook_secret = (webhook_secret or "").strip()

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
        payload = _create_payload(req)
        try:
            resp = await _http().post(_INVOICES, json=payload, headers=self._headers(self.api_key))
        except httpx.HTTPError as exc:
            logger.warning("TonPays create transport error: %s", type(exc).__name__)
            raise ValueError(_CUSTOMER_NETWORK) from None
        if resp.status_code != 201:
            _log_failed("create", resp)
            raise ValueError(_CUSTOMER_REQUEST_FAILED)
        try:
            response = resp.json()
        except ValueError:
            logger.warning("TonPays create: invalid JSON")
            raise ValueError(_CUSTOMER_BAD_RESPONSE) from None
        data = _v2_data(response) if isinstance(response, dict) else {}
        ref = data.get("invoice_id")
        if not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", ref):
            logger.warning("TonPays create: missing or invalid invoice ID")
            raise ValueError(_CUSTOMER_BAD_RESPONSE)
        if data.get("order_id") != payload["order_id"]:
            logger.warning("TonPays create: wrong order ID")
            raise ValueError(_CUSTOMER_BAD_RESPONSE)
        if not _matches_amount(data, req.amount):
            logger.warning("TonPays create: wrong currency or amount")
            raise ValueError(_CUSTOMER_BAD_RESPONSE)
        return CheckoutResult(
            ref,
            _checkout_url(data, ref),
            {
                "merchant_ref": payload["order_id"],
                "amount": req.amount,
                "tonpays_version": 2,
            },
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
                self._check_url(invoice_ref) if self.legacy else f"{_INVOICES}{quote(invoice_ref, safe='')}/",
                headers=self._headers(self.api_key),
            )
        except httpx.HTTPError as exc:
            logger.warning("TonPays verify transport error: %s", type(exc).__name__)
            return VerifyResult(ok=False, external_ref=invoice_ref, message=_CUSTOMER_NETWORK)
        if resp.status_code >= 400:
            _log_failed("verify", resp)
            return VerifyResult(ok=False, external_ref=invoice_ref, message=_CUSTOMER_REQUEST_FAILED)
        try:
            data = resp.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            logger.warning("TonPays verify: invalid JSON object")
            return VerifyResult(ok=False, external_ref=invoice_ref, message=_CUSTOMER_BAD_RESPONSE)

        if not self.legacy:
            return _verify_v2(data, invoice_ref, expected_invoice_id, expected_amount)
        return self._verify_legacy(data, invoice_ref, expected_invoice_id, expected_amount)

    @staticmethod
    def _verify_legacy(
        data: dict[str, Any], invoice_ref: str, expected_invoice_id: str | int | None, expected_amount: int
    ) -> VerifyResult:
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
        returned = result.get("invoice_id")
        returned_ref = "" if returned is None else str(returned).strip()
        if returned_ref and returned_ref != invoice_ref:
            return VerifyResult(False, invoice_ref, message=_CUSTOMER_WRONG_INVOICE, review_reason="invoice_mismatch")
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
