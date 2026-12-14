"""CubePay (کیوب‌پی) adapter: card-to-card invoices confirmed from the merchant's bank SMS.

Card API (https://github.com/cubepy/cubepay-doc, docs/API-REFERENCE.md and openapi.yaml):
  POST https://cubevps.ir/smspay/api/create-payment.php   Bearer token -> authority + payment_link
  POST https://cubevps.ir/smspay/api/verify-payment.php   Bearer token, {authority} -> succeeds once

Amounts on the wire are Rial; PGClockBot stores Toman. The payer transfers
``pay_amount_toman``, a little above the order, so the bank SMS matches one invoice; the
verify answer carries the order amount, and that is what is compared.

Only the first successful verify answers 200; a repeat answers ``409``. A 409 counts as
paid: an earlier verify of ours may have succeeded before a crash or timeout, and the
settlement claim, not the gateway, stops a double credit. A settlement sent to review
never verifies again. The callback is an unsigned notice and is never trusted: the
settlement's saved authority is verified with the shop's token.
"""

from __future__ import annotations

import logging
import re
import secrets
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

from app.services.payment_providers.base import (
    CheckoutRequest,
    CheckoutResult,
    VerifyResult,
    response_field_names,
)
from app.services.outbound_proxy import ProxyRoute, route_http_client

logger = logging.getLogger(__name__)

_API = "https://cubevps.ir/smspay/api"
_PAY_HOST = "cubevps.ir"
_PAY_PATH = "/smspay/pay.php"
_AUTHORITY = re.compile(r"[A-Za-z0-9]{8,64}")
_RIALS_PER_TOMAN = 10
_MIN_RIALS = 1000
_DESCRIPTION_MAX = 200
# Our order id: the settlement id plus a random tail. CubePay hands back the open invoice
# for a repeated order id, and a fresh checkout of the same settlement needs a new one.
_ORDER_ID_PREFIX = "pgc"
_VERIFIED = "verified"
_ALREADY_VERIFIED = 409
# 402 not paid yet, 404 unknown authority, 410 expired or failed: nothing to credit.
_NOT_PAID_CODES = frozenset({402, 404, 410})
_ERROR = "ارتباط با کیوب‌پی ناموفق بود. دوباره تلاش کنید."
_NOT_PAID = "پرداخت کیوب‌پی هنوز تأیید نشده است."
_WRONG_AMOUNT = "مبلغ تأییدشده با سفارش هم‌خوانی ندارد."
_WRONG_ORDER = "شناسهٔ سفارش تأییدشده با این پرداخت یکی نیست."
_BAD_TOKEN = "توکن API کیوب‌پی تنظیم نشده است."
_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = route_http_client(ProxyRoute.PAYMENT, timeout=httpx.Timeout(20, connect=10), follow_redirects=False)
    return _client


def _payment_link_matches(link: object, authority: str) -> bool:
    if not isinstance(link, str):
        return False
    parts = urlparse(link)
    return (
        parts.scheme == "https"
        and parts.hostname == _PAY_HOST
        and parts.port is None
        and not parts.username
        and parts.path == _PAY_PATH
        and parse_qs(parts.query).get("authority") == [authority]
    )


def _checkout(data: dict[str, Any], *, order_id: str) -> CheckoutResult:
    authority = data.get("authority")
    link = data.get("payment_link")
    if (
        data.get("success") is not True
        or not isinstance(authority, str)
        or not _AUTHORITY.fullmatch(authority)
        or not _payment_link_matches(link, authority)
    ):
        logger.warning("CubePay rejected invoice response, fields=%r", response_field_names(data))
        raise ValueError(_ERROR)
    # The card number and holder in the answer are not kept: the payment page shows them.
    return CheckoutResult(external_ref=authority, checkout_url=str(link), raw={"merchant_ref": order_id})


def _toman_amount(raw: object) -> int:
    """A positive whole toman amount; ``ValueError`` for anything else (bool included)."""
    if type(raw) is not int or raw <= 0:
        raise ValueError(_ERROR)
    return raw


class CubePayAdapter:
    name = "cubepay"

    def __init__(self, *, api_token: str) -> None:
        self._token = (api_token or "").strip()

    async def _post(self, endpoint: str, body: dict[str, Any]) -> httpx.Response:
        if not self._token:
            raise ValueError(_BAD_TOKEN)
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        try:
            return await _http().post(f"{_API}/{endpoint}", json=body, headers=headers)
        except httpx.HTTPError as exc:
            logger.warning("CubePay %s failed: %s", endpoint, type(exc).__name__)
            raise ValueError(_ERROR) from exc

    async def create_checkout(self, req: CheckoutRequest) -> CheckoutResult:
        rials = _toman_amount(req.amount) * _RIALS_PER_TOMAN
        if req.currency != "IRT" or rials < _MIN_RIALS or not req.callback_url.startswith("https://"):
            raise ValueError(_ERROR)
        order_id = f"{_ORDER_ID_PREFIX}-{int(req.settlement_id)}-{secrets.token_hex(4)}"
        body = {
            "amount": rials,
            "order_id": order_id,
            "callback_url": req.callback_url,
            "type": "card",
            # Send the payer's browser back to the panel's payment status page.
            "redirect_after_payment": True,
            "description": (req.description or "")[:_DESCRIPTION_MAX],
        }
        response = await self._post("create-payment.php", body)
        if response.status_code != 200:
            logger.warning("CubePay create-payment answered HTTP %s", response.status_code)
            raise ValueError(_ERROR)
        try:
            data = response.json()
        except ValueError:
            raise ValueError(_ERROR) from None
        if not isinstance(data, dict):
            raise ValueError(_ERROR)
        return _checkout(data, order_id=order_id)

    async def verify(
        self,
        *,
        external_ref: str,
        amount: int,
        callback_params: dict[str, Any],
        expected_invoice_id: str | int | None = None,
    ) -> VerifyResult:
        authority = (external_ref or "").strip()
        if not _AUTHORITY.fullmatch(authority):
            return VerifyResult(False, authority, message=_ERROR)
        try:
            response = await self._post("verify-payment.php", {"authority": authority})
        except ValueError as exc:
            return VerifyResult(False, authority, message=str(exc))
        if response.status_code == _ALREADY_VERIFIED:
            logger.info("CubePay authority %s was already verified", authority)
            return VerifyResult(True, authority, amount=int(amount))
        if response.status_code != 200:
            if response.status_code not in _NOT_PAID_CODES:
                logger.warning("CubePay verify-payment answered HTTP %s", response.status_code)
            return VerifyResult(False, authority, message=_NOT_PAID)
        try:
            data = response.json()
        except ValueError:
            return VerifyResult(False, authority, message=_ERROR)
        if not isinstance(data, dict) or data.get("success") is not True or data.get("status") != _VERIFIED:
            return VerifyResult(False, authority, message=_NOT_PAID)
        return _verified(data, authority=authority, amount=int(amount), order_id=str(expected_invoice_id or ""))


def _verified(data: dict[str, Any], *, authority: str, amount: int, order_id: str) -> VerifyResult:
    """The outcome of the one successful verify: the money is held, so a mismatch is reviewed."""
    paid_rials = data.get("amount")
    if type(paid_rials) is not int or paid_rials != amount * _RIALS_PER_TOMAN:
        logger.warning("CubePay authority %s verified a different amount", authority)
        return VerifyResult(False, authority, message=_WRONG_AMOUNT, review_reason="amount_mismatch")
    if not order_id or data.get("order_id") != order_id:
        logger.warning("CubePay authority %s verified another order id", authority)
        return VerifyResult(False, authority, amount=amount, message=_WRONG_ORDER, review_reason="invoice_mismatch")
    return VerifyResult(True, authority, amount=amount)
