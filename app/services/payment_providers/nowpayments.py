"""NOWPayments adapter: hosted crypto invoices priced in US dollars.

API v1 (official SDK https://github.com/NowPaymentsIO/nowpayments-sdk-nodejs):
  POST https://api.nowpayments.io/v1/invoice             x-api-key -> invoice id + invoice_url
  GET  https://api.nowpayments.io/v1/payment/{payment_id} x-api-key -> payment status, read-only

The customer picks a coin on the invoice page; each attempt becomes a payment of that
invoice with its own ``payment_id``, which only the IPN (instant payment notification)
tells us. The IPN body is never trusted: its ``payment_id`` is looked up with our API key,
and only a payment of the invoice saved for this settlement, carrying our ``order_id``
and status ``finished``, is paid. ``partially_paid`` means the gateway holds less than the
invoice, so it goes to staff review instead of a credit.

The IPN carries ``x-nowpayments-sig``: hex HMAC-SHA512, with the shop's IPN secret, of
the JSON body with every object's keys sorted, serialized as JavaScript's
``JSON.stringify`` writes it (no spaces, the shortest number form).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import re
import secrets
from decimal import ROUND_UP, Decimal, InvalidOperation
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

_API = "https://api.nowpayments.io/v1"
_INVOICE_HOST = "nowpayments.io"
_INVOICE_PATH = "/payment/"
_PRICE_CURRENCY = "usd"
_CENT = Decimal("0.01")
_MAX_PRICE = Decimal(1_000_000)
_ID = re.compile(r"[0-9]{1,20}")
_DESCRIPTION_MAX = 200
# Our order id: the settlement id plus a random tail, so a retried checkout of the same
# settlement never reuses an invoice the customer may have left half paid.
_ORDER_ID_PREFIX = "pgc"
_FINISHED = "finished"
_PARTIALLY_PAID = "partially_paid"
_CLOSED_UNPAID = frozenset({"failed", "refunded", "expired", "cancelled", "canceled"})
# JavaScript writes a number in exponent form outside this decimal-exponent range.
_JS_PLAIN_MIN_EXP = -6
_JS_PLAIN_MAX_EXP = 21

PRICE_USD_KEY = "price_usd"
_ERROR = "ارتباط با NOWPayments ناموفق بود. دوباره تلاش کنید."
_NOT_PAID = "پرداخت NOWPayments هنوز کامل نشده است."
_CLOSED = "پرداخت NOWPayments ناموفق یا منقضی شد."
_BAD_KEY = "کلید API درگاه NOWPayments تنظیم نشده است."
_BAD_PRICE = "مبلغ دلاری این پرداخت معتبر نیست."
_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = route_http_client(ProxyRoute.PAYMENT, timeout=httpx.Timeout(20, connect=10), follow_redirects=False)
    return _client


def _js_number(value: float) -> str:
    """``value`` as JavaScript's ``Number.prototype.toString`` writes it."""
    if not math.isfinite(value):
        return "null"
    if value == 0:
        return "0"
    sign, digit_tuple, exponent = Decimal(repr(value)).normalize().as_tuple()
    digits = "".join(map(str, digit_tuple))
    point = int(exponent) + len(digits)  # value = 0.<digits> x 10**point
    prefix = "-" if sign else ""
    if len(digits) <= point <= _JS_PLAIN_MAX_EXP:
        return prefix + digits + "0" * (point - len(digits))
    if 0 < point <= _JS_PLAIN_MAX_EXP:
        return f"{prefix}{digits[:point]}.{digits[point:]}"
    if _JS_PLAIN_MIN_EXP < point <= 0:
        return f"{prefix}0.{'0' * -point}{digits}"
    power = point - 1
    mantissa = digits if len(digits) == 1 else f"{digits[0]}.{digits[1:]}"
    return f"{prefix}{mantissa}e{'+' if power > 0 else '-'}{abs(power)}"


def _sorted_json(value: Any) -> str:
    """``JSON.stringify`` of ``value`` with every object's keys sorted, as the SDK signs it."""
    if isinstance(value, dict):
        items = sorted(value.items(), key=lambda item: item[0])
        return "{" + ",".join(f"{json.dumps(k, ensure_ascii=False)}:{_sorted_json(v)}" for k, v in items) + "}"
    if isinstance(value, list):
        return "[" + ",".join(_sorted_json(item) for item in value) + "]"
    if isinstance(value, bool) or value is None or isinstance(value, (str, int)):
        return json.dumps(value, ensure_ascii=False)
    return _js_number(float(value))


def ipn_signature(*, secret: str, payload: dict[str, Any]) -> str:
    """The ``x-nowpayments-sig`` NOWPayments sends with ``payload``."""
    message = _sorted_json(payload).encode("utf-8")
    return hmac.new(secret.strip().encode("utf-8"), message, hashlib.sha512).hexdigest()


def ipn_signature_valid(*, secret: str, body: bytes, signature: str) -> bool:
    """Whether ``signature`` signs this raw IPN body with the shop's IPN secret."""
    if not secret.strip() or not signature:
        return False
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, ValueError):
        return False
    if not isinstance(payload, dict):
        return False
    return hmac.compare_digest(ipn_signature(secret=secret, payload=payload), signature.strip().lower())


def usd_price(raw: object) -> Decimal:
    """A positive dollar price in whole cents; ``ValueError`` for anything else."""
    try:
        price = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        raise ValueError(_BAD_PRICE) from None
    if not price.is_finite() or price <= 0 or price > _MAX_PRICE or price != price.quantize(_CENT):
        raise ValueError(_BAD_PRICE)
    return price


def usd_price_for(units_micro: int) -> Decimal:
    """Dollars for an amount in millionths, rounded up to the cent so the shop is never short."""
    return (Decimal(int(units_micro)) / Decimal(10**6)).quantize(_CENT, rounding=ROUND_UP)


def _id_text(raw: object) -> str:
    """A NOWPayments id (sent as a number or a string), or "" when it is not one."""
    if isinstance(raw, bool):
        return ""
    text = str(raw).strip() if isinstance(raw, (int, str)) else ""
    return text if _ID.fullmatch(text) else ""


def _invoice_link_matches(link: object, invoice_id: str) -> bool:
    if not isinstance(link, str):
        return False
    parts = urlparse(link)
    return (
        parts.scheme == "https"
        and parts.hostname == _INVOICE_HOST
        and parts.port is None
        and not parts.username
        and parts.path == _INVOICE_PATH
        and parse_qs(parts.query).get("iid") == [invoice_id]
    )


def _checkout(data: dict[str, Any], *, order_id: str, price: Decimal) -> CheckoutResult:
    invoice_id = _id_text(data.get("id"))
    link = data.get("invoice_url")
    if not invoice_id or data.get("order_id") != order_id or not _invoice_link_matches(link, invoice_id):
        logger.warning("NOWPayments rejected invoice response, fields=%r", response_field_names(data))
        raise ValueError(_ERROR)
    return CheckoutResult(
        external_ref=invoice_id,
        checkout_url=str(link),
        raw={"merchant_ref": order_id, PRICE_USD_KEY: str(price)},
    )


def _invoice_body(*, req: CheckoutRequest, order_id: str, price: Decimal) -> bytes:
    fields = {
        "price_currency": _PRICE_CURRENCY,
        "order_id": order_id,
        "order_description": (req.description or "")[:_DESCRIPTION_MAX],
        "ipn_callback_url": req.callback_url,
        "success_url": req.return_url,
        "cancel_url": req.return_url,
    }
    # The price is a JSON number; writing it from the Decimal keeps it exact (no float).
    return json.dumps({**fields, "price_amount": "__PRICE__"}).replace('"__PRICE__"', str(price)).encode()


class NowPaymentsAdapter:
    name = "nowpayments"

    def __init__(self, *, api_key: str) -> None:
        self._key = (api_key or "").strip()

    async def _send(self, method: str, url: str, content: bytes | None = None) -> httpx.Response:
        if not self._key:
            raise ValueError(_BAD_KEY)
        headers = {"x-api-key": self._key, "Accept": "application/json"}
        if content is not None:
            headers["Content-Type"] = "application/json"
        try:
            return await _http().request(method, url, headers=headers, content=content)
        except httpx.HTTPError as exc:
            logger.warning("NOWPayments %s request failed: %s", method, type(exc).__name__)
            raise ValueError(_ERROR) from exc

    async def create_checkout(self, req: CheckoutRequest) -> CheckoutResult:
        price = usd_price((req.metadata or {}).get(PRICE_USD_KEY))
        if not req.callback_url.startswith("https://"):
            raise ValueError(_ERROR)
        order_id = f"{_ORDER_ID_PREFIX}-{int(req.settlement_id)}-{secrets.token_hex(4)}"
        body = _invoice_body(req=req, order_id=order_id, price=price)
        response = await self._send("POST", f"{_API}/invoice", body)
        if response.status_code not in (200, 201):
            logger.warning("NOWPayments invoice create answered HTTP %s", response.status_code)
            raise ValueError(_ERROR)
        try:
            data = response.json()
        except ValueError:
            raise ValueError(_ERROR) from None
        if not isinstance(data, dict):
            raise ValueError(_ERROR)
        return _checkout(data, order_id=order_id, price=price)

    async def _payment(self, payment_id: str) -> dict[str, Any]:
        response = await self._send("GET", f"{_API}/payment/{payment_id}")
        if response.status_code != 200:
            logger.warning("NOWPayments payment status answered HTTP %s", response.status_code)
            raise ValueError(_ERROR)
        try:
            data = response.json()
        except ValueError:
            raise ValueError(_ERROR) from None
        if not isinstance(data, dict):
            raise ValueError(_ERROR)
        return data

    async def verify(
        self,
        *,
        external_ref: str,
        amount: int,
        callback_params: dict[str, Any],
        expected_invoice_id: str | int | None = None,
    ) -> VerifyResult:
        invoice_id = (external_ref or "").strip()
        payment_id = _id_text(callback_params.get("payment_id"))
        if not payment_id or not invoice_id:
            # The browser return carries no payment id; the IPN or the poller brings it.
            return VerifyResult(False, invoice_id, message=_NOT_PAID)
        try:
            data = await self._payment(payment_id)
        except ValueError as exc:
            return VerifyResult(False, invoice_id, message=str(exc))
        if _id_text(data.get("invoice_id")) != invoice_id:
            # Not a payment of this settlement's invoice: an id from someone else's IPN.
            logger.warning("NOWPayments payment %s belongs to another invoice", payment_id)
            return VerifyResult(False, invoice_id, message=_NOT_PAID)
        order_id = str(expected_invoice_id or "")
        expected_usd_raw = callback_params.get("_expected_price_usd")
        expected_usd: Decimal | None = None
        if expected_usd_raw not in (None, ""):
            try:
                expected_usd = Decimal(str(expected_usd_raw))
            except Exception:
                expected_usd = None
        return _payment_result(
            data,
            invoice_id=invoice_id,
            payment_id=payment_id,
            amount=amount,
            order_id=order_id,
            expected_price_usd=expected_usd,
        )


def _payment_result(
    data: dict[str, Any],
    *,
    invoice_id: str,
    payment_id: str,
    amount: int,
    order_id: str,
    expected_price_usd: Decimal | None = None,
) -> VerifyResult:
    """The outcome of a payment already known to belong to the settlement's invoice."""
    status = str(data.get("payment_status") or "").strip().lower()
    paid_at = str(data.get("updated_at") or "")[:64]
    currency = str(data.get("price_currency") or "").strip().lower()
    if not order_id or data.get("order_id") != order_id or currency != _PRICE_CURRENCY:
        logger.warning("NOWPayments payment %s does not match the saved order", payment_id)
        return VerifyResult(
            False, invoice_id, message=_NOT_PAID, reference=payment_id, review_reason="invoice_mismatch"
        )
    if expected_price_usd is not None:
        raw_price = data.get("price_amount")
        try:
            actual_usd = Decimal(str(raw_price))
        except Exception:
            actual_usd = Decimal("-1")
        if actual_usd < expected_price_usd - Decimal("0.01"):
            logger.warning(
                "NOWPayments payment %s price_amount=%s below expected=%s",
                payment_id,
                raw_price,
                expected_price_usd,
            )
            return VerifyResult(
                False, invoice_id, message=_NOT_PAID, reference=payment_id, review_reason="amount_mismatch"
            )
    if status == _FINISHED:
        return VerifyResult(True, invoice_id, amount=int(amount), reference=payment_id, paid_at=paid_at)
    if status == _PARTIALLY_PAID:
        return VerifyResult(
            False, invoice_id, message=_NOT_PAID, reference=payment_id, paid_at=paid_at, review_reason="partially_paid"
        )
    if status in _CLOSED_UNPAID:
        return VerifyResult(False, invoice_id, message=_CLOSED)
    # waiting / confirming / confirmed / sending: the poller re-checks this payment id.
    return VerifyResult(False, invoice_id, message=_NOT_PAID, reference=payment_id)
