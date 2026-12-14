"""BluPal live invoices. PGClockBot stores Toman, BluPal expects integer rials."""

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
_API = "https://blupal.top/api/v1/invoices"
_LINK = re.compile(r"https://blupal\.top/payment/[A-Za-z0-9_-]{1,256}")
_RIALS_PER_TOMAN = 10
_MIN_TOMAN = 10_000
_MAX_TOMAN = 50_000_000
_ERROR = "ارتباط با بلوپال ناموفق بود. دوباره تلاش کنید."
_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = route_http_client(ProxyRoute.PAYMENT, timeout=httpx.Timeout(15, connect=5), follow_redirects=False)
    return _client


def invoice_ref(value: object) -> str:
    if type(value) is int and 0 < value < 10**20:
        return str(value)
    return ""


def _transaction_ref(value: object) -> str:
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        return value
    return invoice_ref(value)


def _checkout(data: dict[str, Any], rials: int) -> CheckoutResult:
    ref = invoice_ref(data.get("invoice_id"))
    link = data.get("payment_link")
    if (
        data.get("success") is not True
        or data.get("mode") != "live"
        or data.get("status") != "PENDING"
        or not ref
        or type(data.get("amount")) is not int
        or data["amount"] != rials
        or not isinstance(link, str)
        or not _LINK.fullmatch(link)
    ):
        logger.warning("BluPal rejected invoice response, fields=%r", response_field_names(data))
        raise ValueError(_ERROR)
    return CheckoutResult(external_ref=ref, checkout_url=link)


class BluPalAdapter:
    name = "blupal"

    def __init__(self, *, api_key: str) -> None:
        self._key = api_key.strip()

    async def _request(self, path: str, *, rials: int | None = None) -> dict[str, Any]:
        if not self._key.startswith("blu_live_") or not self._key.isascii() or not self._key.isprintable():
            raise ValueError("کلید فعال بلوپال برای پرداخت واقعی لازم است.")
        headers = {"X-API-Key": self._key}
        try:
            if rials is None:
                response = await _http().get(f"{_API}/{path}", headers=headers)
            else:
                response = await _http().post(f"{_API}/{path}", headers=headers, json={"amount": rials})
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as exc:
            logger.warning("BluPal HTTP status=%s", exc.response.status_code)
            raise ValueError(_ERROR) from None
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("BluPal request failed (%s)", type(exc).__name__)
            raise ValueError(_ERROR) from None
        if not isinstance(data, dict):
            raise ValueError(_ERROR)
        return data

    async def create_checkout(self, req: CheckoutRequest) -> CheckoutResult:
        if req.currency != "IRT" or type(req.amount) is not int or not _MIN_TOMAN <= req.amount <= _MAX_TOMAN:
            raise ValueError("مبلغ بلوپال باید بین ۱۰٬۰۰۰ و ۵۰٬۰۰۰٬۰۰۰ تومان باشد.")
        rials = req.amount * _RIALS_PER_TOMAN
        return _checkout(await self._request("create", rials=rials), rials)

    async def verify(
        self,
        *,
        external_ref: str,
        amount: int,
        callback_params: dict[str, Any],
        expected_invoice_id: int | None = None,
    ) -> VerifyResult:
        if not re.fullmatch(r"[1-9][0-9]{0,19}", external_ref):
            return VerifyResult(False, external_ref, message=_ERROR)
        try:
            data = await self._request(external_ref)
        except ValueError as exc:
            return VerifyResult(False, external_ref, message=str(exc), transient_error=True)
        if data.get("success") is not True or data.get("mode") != "live" or data.get("status") != "PAID":
            return VerifyResult(False, external_ref, message="پرداخت بلوپال تأیید نشده است.")
        if invoice_ref(data.get("invoice_id")) != external_ref:
            return VerifyResult(False, external_ref, review_reason="invoice_mismatch")
        # final_amount includes 0–999 extra rials for matching bank transfers.
        paid = data.get("amount")
        if type(paid) is not int or paid <= 0 or paid != amount * _RIALS_PER_TOMAN:
            return VerifyResult(False, external_ref, review_reason="amount_mismatch")
        return VerifyResult(True, external_ref, amount=amount, reference=_transaction_ref(data.get("transaction_id")))
