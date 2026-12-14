"""Variza (واریزا) adapter: card-to-card payment links confirmed by a signed webhook.

API v1 (official PHP SDK https://github.com/the6fallenangel/variza-php-sdk):
  POST https://variza.ir/api/v1/pay   Bearer token, {amount, return_url, title, expires_in}
                                      -> 201 {slug, pay_url, amount, expires_at}

Amounts are Toman on both ends. Variza has no status API: once a payment is confirmed it
POSTs ``{"event": "payment.paid", "slug", "attempt_code", "amount", "status": "paid"}``
to the account's webhook address, signed in ``X-Webhook-Signature`` as
``sha256=<hex HMAC-SHA256 of the raw body>`` with the account's webhook secret. That
signed event is the only confirmation, so a link is never created without a secret, and
the browser return never settles anything.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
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

_API = "https://variza.ir/api/v1/pay"
_PAY_PAGE = "https://variza.ir/pay/"
_SLUG = re.compile(r"[A-Za-z0-9_-]{1,64}")
_MIN_TOMAN = 1000
_TITLE_MAX = 100
# A link outlives the checkout so a slow card transfer still lands on an open link.
_EXPIRES_IN = "1h"
_SIGNATURE_PREFIX = "sha256="
_PAID_EVENT = "payment.paid"
_PAID_STATUS = "paid"
_ATTEMPT_CODE_MAX = 64
_ERROR = "ارتباط با واریزا ناموفق بود. دوباره تلاش کنید."
_AWAITING = "پرداخت واریزا هنوز تأیید نشده است؛ پس از تأیید خودکار، نتیجه در ربات اعلام می‌شود."
_LESS_PAID = "مبلغ تأییدشدهٔ واریزا کمتر از مبلغ سفارش است."
_NOT_CONFIGURED = "توکن API یا رمز وب‌هوک واریزا تنظیم نشده است."
_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = route_http_client(ProxyRoute.PAYMENT, timeout=httpx.Timeout(20, connect=10), follow_redirects=False)
    return _client


def webhook_signature_valid(*, secret: str, body: bytes, signature: str) -> bool:
    """``X-Webhook-Signature``: ``sha256=`` (optional) and the hex HMAC-SHA256 of the raw body."""
    if not secret or not signature:
        return False
    provided = signature.strip()
    if provided.startswith(_SIGNATURE_PREFIX):
        provided = provided[len(_SIGNATURE_PREFIX):]
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, provided.lower())


def event_slug(payload: dict[str, Any]) -> str:
    """The payment link a webhook event is about, or "" when it names none."""
    slug = payload.get("slug")
    return slug if isinstance(slug, str) and _SLUG.fullmatch(slug) else ""


def paid_event_result(payload: dict[str, Any], *, slug: str, amount: int) -> VerifyResult | None:
    """What a signed event says about the link ``slug`` of an order of ``amount`` toman.

    None for any event other than a paid one. Less than the order is held by Variza and
    goes to staff review; the order amount or more credits the order amount.
    """
    if payload.get("event") != _PAID_EVENT or payload.get("status") != _PAID_STATUS or event_slug(payload) != slug:
        return None
    paid = payload.get("amount")
    attempt = payload.get("attempt_code")
    reference = attempt[:_ATTEMPT_CODE_MAX] if isinstance(attempt, str) else ""
    paid_at = str(payload.get("sent_at") or "")[:64]
    if type(paid) is not int or paid < amount:
        logger.warning("Variza link %s confirmed less than the order", slug)
        return VerifyResult(
            False, slug, message=_LESS_PAID, reference=reference, paid_at=paid_at, review_reason="amount_mismatch"
        )
    return VerifyResult(True, slug, amount=int(amount), reference=reference, paid_at=paid_at)


def _checkout(data: dict[str, Any], *, amount: int) -> CheckoutResult:
    slug = event_slug(data)
    link = data.get("pay_url")
    if not slug or link != f"{_PAY_PAGE}{slug}" or type(data.get("amount")) is not int or data["amount"] != amount:
        logger.warning("Variza rejected pay link response, fields=%r", response_field_names(data))
        raise ValueError(_ERROR)
    return CheckoutResult(external_ref=slug, checkout_url=link)


class VarizaAdapter:
    name = "variza"

    def __init__(self, *, api_token: str, webhook_secret: str) -> None:
        self._token = (api_token or "").strip()
        self._has_webhook_secret = bool((webhook_secret or "").strip())

    async def create_checkout(self, req: CheckoutRequest) -> CheckoutResult:
        if not self._token or not self._has_webhook_secret:
            # Without the secret no payment on this link could ever be confirmed.
            raise ValueError(_NOT_CONFIGURED)
        amount = req.amount
        if type(amount) is not int or amount < _MIN_TOMAN or req.currency != "IRT":
            raise ValueError(_ERROR)
        if not req.return_url.startswith("https://"):
            raise ValueError(_ERROR)
        body = {
            "amount": amount,
            "return_url": req.return_url,
            "title": (req.description or "")[:_TITLE_MAX],
            "expires_in": _EXPIRES_IN,
        }
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        try:
            response = await _http().post(_API, json=body, headers=headers)
        except httpx.HTTPError as exc:
            logger.warning("Variza pay request failed: %s", type(exc).__name__)
            raise ValueError(_ERROR) from exc
        if response.status_code != 201:
            logger.warning("Variza pay answered HTTP %s", response.status_code)
            raise ValueError(_ERROR)
        try:
            data = response.json()
        except ValueError:
            raise ValueError(_ERROR) from None
        if not isinstance(data, dict):
            raise ValueError(_ERROR)
        return _checkout(data, amount=amount)

    async def verify(
        self,
        *,
        external_ref: str,
        amount: int,
        callback_params: dict[str, Any],
        expected_invoice_id: str | int | None = None,
    ) -> VerifyResult:
        """The browser return proves nothing and there is no status API: wait for the webhook."""
        return VerifyResult(False, (external_ref or "").strip(), message=_AWAITING)
