"""Tetraminator invoices use Toman. A callback only prompts a fresh inquiry."""

from __future__ import annotations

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
_API = "https://api.tetraminator.com/v1"
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_ERROR = "ارتباط با تترامیناتور ناموفق بود. دوباره تلاش کنید."
_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = route_http_client(ProxyRoute.PAYMENT, timeout=httpx.Timeout(20, connect=10), follow_redirects=False)
    return _client


def _checkout(data: dict[str, Any]) -> CheckoutResult:
    ref = data.get("pay_id")
    if data.get("status") is not True or not isinstance(ref, str) or not _ID.fullmatch(ref):
        raise ValueError(_ERROR)
    # Only forward documented Telegram destinations for this exact invoice.
    bot = "https://t.me/tetraminator_bot"
    for field, link in (
        ("url", f"{bot}/pay?startapp=choice-{ref}"),
        ("gateway_link", f"{bot}/pay?startapp=bank-{ref}"),
        ("payment_link", f"{bot}?start=pay_{ref}"),
    ):
        if data.get(field) == link:
            return CheckoutResult(external_ref=ref, checkout_url=link)
    logger.warning("Tetraminator rejected checkout links, fields=%r", response_field_names(data))
    raise ValueError(_ERROR)


class TetraminatorAdapter:
    name = "tetraminator"

    def __init__(self, *, api_key: str) -> None:
        self._key = api_key.strip()

    async def _request(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self._key or not self._key.isascii() or not self._key.isprintable():
            raise ValueError("کلید تترامیناتور تنظیم نشده یا نامعتبر است.")
        headers = {"X-API-KEY": self._key}
        try:
            if body is None:
                response = await _http().get(_API + path, headers=headers)
            else:
                response = await _http().post(_API + path, headers=headers, json=body)
        except httpx.HTTPError as exc:
            logger.warning("Tetraminator request failed (%s)", type(exc).__name__)
            raise ValueError(_ERROR) from None
        if response.status_code != (200 if body is None else 201):
            logger.warning("Tetraminator HTTP status=%s", response.status_code)
            raise ValueError(_ERROR)
        try:
            data = response.json()
        except ValueError:
            logger.warning("Tetraminator returned invalid JSON")
            raise ValueError(_ERROR) from None
        if not isinstance(data, dict):
            raise ValueError(_ERROR)
        return data

    async def create_checkout(self, req: CheckoutRequest) -> CheckoutResult:
        if req.currency != "IRT" or req.amount <= 0 or not req.callback_url.startswith("https://"):
            raise ValueError(_ERROR)
        data = await self._request("/invoice/create", {"price": req.amount, "callback_url": req.callback_url})
        return _checkout(data)

    async def verify(
        self,
        *,
        external_ref: str,
        amount: int,
        callback_params: dict[str, Any],
        expected_invoice_id: int | None = None,
    ) -> VerifyResult:
        if not _ID.fullmatch(external_ref):
            return VerifyResult(False, external_ref, message=_ERROR)
        try:
            data = await self._request(f"/payment/inquiry/{external_ref}")
        except ValueError as exc:
            return VerifyResult(False, external_ref, message=str(exc))
        if data.get("status") is not True or data.get("payment_status") != "paid":
            return VerifyResult(False, external_ref, message="پرداخت هنوز تأیید نشده است.")
        if data.get("pay_id") != external_ref:
            return VerifyResult(False, external_ref, review_reason="invoice_mismatch")
        # Compare the original price, never the fee-inclusive payable value.
        paid = data.get("amount")
        if type(paid) is not int or paid != amount or paid <= 0:
            return VerifyResult(False, external_ref, review_reason="amount_mismatch")
        return VerifyResult(True, external_ref, amount=paid)
