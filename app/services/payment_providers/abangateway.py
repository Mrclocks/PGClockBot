"""AbanGateway (آبان گیت وی) adapter: card-to-card invoices confirmed from bank SMS.

API v1 (https://github.com/AbanGateway/docs, api/invoices.md and api/webhooks.md):
  POST https://api.abangateway.ir/api/v1/invoices                 Bearer key -> invoice
  GET  https://api.abangateway.ir/api/v1/invoices/{invoice_id}    current state, read-only
  POST https://api.abangateway.ir/api/v1/invoices/{invoice_id}/verify   succeeds once

Amounts on the wire are Rial and must be whole Toman; PGClockBot stores Toman. The payer
transfers ``payable_rial``, a few Rial above the order, so the bank SMS matches one
invoice; the order amount is ``amount_rial`` and that is what is compared.

Verify reads the invoice first and only then calls the one-time ``verify``. Its ``409
already_verified`` counts as paid: an earlier verify of ours may have succeeded before a
crash or timeout, and the settlement claim, not the gateway, stops a double credit. The
webhook body is never trusted; the route checks its signature and then this verify runs.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from typing import Any

import httpx

from app.services.payment_providers.base import (
    CheckoutRequest,
    CheckoutResult,
    VerifyResult,
    response_field_names,
)
from app.services.outbound_proxy import ProxyRoute, route_http_client

logger = logging.getLogger(__name__)

_API = "https://api.abangateway.ir/api/v1/invoices"
_PAY_PAGE = re.compile(r"https://abangateway\.ir/pay/(inv_[A-Za-z0-9]{1,64})")
_INVOICE_ID = re.compile(r"inv_[A-Za-z0-9]{1,64}")
_KEY = re.compile(r"ag_(live|test)_[a-z2-9]{48}")
_TEST_KEY_PREFIX = "ag_test_"
_RIALS_PER_TOMAN = 10
_DESCRIPTION_MAX = 1000
# Our order id: the settlement id plus a random tail. The API returns the earlier invoice
# for a repeated order id even after it expired, and a fresh checkout must get a new one.
_ORDER_ID_PREFIX = "pgc"
_PAID = "paid"
_ALREADY_VERIFIED = "already_verified"
_ERROR = "ارتباط با آبان گیت وی ناموفق بود. دوباره تلاش کنید."
_NOT_PAID = "پرداخت آبان گیت وی هنوز تأیید نشده است."
_BAD_KEY = "کلید API آبان گیت وی تنظیم نشده یا ناقص است."
_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = route_http_client(ProxyRoute.PAYMENT, timeout=httpx.Timeout(20, connect=10), follow_redirects=False)
    return _client


def is_valid_key(key: str) -> bool:
    """The documented key shape: ``ag_live_`` or ``ag_test_`` and 48 characters."""
    return bool(_KEY.fullmatch(key or ""))


def webhook_signature_valid(*, secret: str, body: bytes, signature: str) -> bool:
    """``X-Signature``: hex HMAC-SHA256 of the raw body with the shop's webhook secret."""
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip().lower())


def _error_code(response: httpx.Response) -> str:
    """``error.code`` of an error answer, or "" when the body has none."""
    try:
        data = response.json()
    except ValueError:
        return ""
    error = data.get("error") if isinstance(data, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) and len(code) <= 64 else ""


def _checkout(data: dict[str, Any], *, rials: int, test_key: bool) -> CheckoutResult:
    invoice_id = data.get("invoice_id")
    link = data.get("payment_url")
    match = _PAY_PAGE.fullmatch(link) if isinstance(link, str) else None
    if (
        not isinstance(invoice_id, str)
        or not _INVOICE_ID.fullmatch(invoice_id)
        or data.get("status") != "pending"
        or type(data.get("amount_rial")) is not int
        or data["amount_rial"] != rials
        or data.get("is_test") is not test_key
        or match is None
        or match.group(1) != invoice_id
    ):
        logger.warning("AbanGateway rejected invoice response, fields=%r", response_field_names(data))
        raise ValueError(_ERROR)
    return CheckoutResult(external_ref=invoice_id, checkout_url=link)


class AbanGatewayAdapter:
    name = "abangateway"

    def __init__(self, *, api_key: str) -> None:
        self._key = (api_key or "").strip()

    @property
    def _is_test_key(self) -> bool:
        return self._key.startswith(_TEST_KEY_PREFIX)

    async def _send(self, method: str, url: str, body: dict[str, Any] | None = None) -> httpx.Response:
        if not is_valid_key(self._key):
            raise ValueError(_BAD_KEY)
        headers = {"Authorization": f"Bearer {self._key}", "Accept": "application/json"}
        try:
            return await _http().request(method, url, headers=headers, json=body)
        except httpx.HTTPError as exc:
            logger.warning("AbanGateway %s failed (%s)", method, type(exc).__name__)
            raise ValueError(_ERROR) from None

    async def _json(self, method: str, url: str, *, expect: int, body: dict[str, Any] | None = None) -> dict:
        response = await self._send(method, url, body)
        if response.status_code != expect:
            logger.warning(
                "AbanGateway HTTP status=%s code=%s", response.status_code, _error_code(response) or "-"
            )
            raise ValueError(_ERROR)
        try:
            data = response.json()
        except ValueError:
            logger.warning("AbanGateway returned invalid JSON")
            raise ValueError(_ERROR) from None
        if not isinstance(data, dict):
            raise ValueError(_ERROR)
        return data

    async def create_checkout(self, req: CheckoutRequest) -> CheckoutResult:
        if (
            req.currency != "IRT"
            or type(req.amount) is not int
            or req.amount <= 0
            or not req.callback_url.startswith("https://")
        ):
            raise ValueError(_ERROR)
        rials = req.amount * _RIALS_PER_TOMAN
        body = {
            "amount_rial": rials,
            "order_id": f"{_ORDER_ID_PREFIX}-{req.settlement_id}-{secrets.token_hex(4)}",
            "callback_url": req.callback_url,
            "return_url": req.return_url,
            "description": (req.description or f"payment #{req.payment_id}")[:_DESCRIPTION_MAX],
        }
        data = await self._json("POST", _API, expect=201, body=body)
        return _checkout(data, rials=rials, test_key=self._is_test_key)

    async def verify(
        self,
        *,
        external_ref: str,
        amount: int,
        callback_params: dict[str, Any],
        expected_invoice_id: int | None = None,
    ) -> VerifyResult:
        if not _INVOICE_ID.fullmatch(external_ref or ""):
            return VerifyResult(False, external_ref, message=_ERROR)
        try:
            invoice = await self._json("GET", f"{_API}/{external_ref}", expect=200)
        except ValueError as exc:
            return VerifyResult(False, external_ref, message=str(exc))
        if invoice.get("status") != _PAID or invoice.get("is_test") is not self._is_test_key:
            return VerifyResult(False, external_ref, message=_NOT_PAID)
        if invoice.get("invoice_id") != external_ref:
            return VerifyResult(False, external_ref, review_reason="invoice_mismatch")
        paid = invoice.get("amount_rial")
        if type(paid) is not int or paid != int(amount) * _RIALS_PER_TOMAN:
            return VerifyResult(False, external_ref, review_reason="amount_mismatch")
        return await self._confirm_once(external_ref, int(amount), invoice)

    async def _confirm_once(self, external_ref: str, amount: int, invoice: dict[str, Any]) -> VerifyResult:
        """The documented one-time verify; a repeated one answers 409 already_verified."""
        try:
            response = await self._send("POST", f"{_API}/{external_ref}/verify")
        except ValueError as exc:
            return VerifyResult(False, external_ref, message=str(exc))
        if response.status_code == 409 and _error_code(response) == _ALREADY_VERIFIED:
            return _paid(external_ref, amount, invoice)
        if response.status_code != 200:
            logger.info(
                "AbanGateway verify not confirmed status=%s code=%s",
                response.status_code,
                _error_code(response) or "-",
            )
            return VerifyResult(False, external_ref, message=_NOT_PAID)
        try:
            data = response.json()
        except ValueError:
            return VerifyResult(False, external_ref, message=_ERROR)
        if not isinstance(data, dict) or data.get("verified") is not True:
            return VerifyResult(False, external_ref, message=_NOT_PAID)
        if data.get("invoice_id") != external_ref:
            return VerifyResult(False, external_ref, review_reason="invoice_mismatch")
        if data.get("amount_rial") != amount * _RIALS_PER_TOMAN:
            return VerifyResult(False, external_ref, review_reason="amount_mismatch")
        return _paid(external_ref, amount, invoice)


def _paid(external_ref: str, amount: int, invoice: dict[str, Any]) -> VerifyResult:
    paid_at = invoice.get("paid_at")
    return VerifyResult(
        True,
        external_ref,
        amount=amount,
        message="verified",
        paid_at=paid_at if isinstance(paid_at, str) and len(paid_at) <= 40 else "",
    )
