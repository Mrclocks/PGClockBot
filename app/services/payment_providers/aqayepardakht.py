"""Aqayepardakht (آقای پرداخت) PSP adapter: create, redirect, server-side verify.

Merchant API v2, as the provider's own WooCommerce plugin uses it:
  POST https://panel.aqayepardakht.ir/api/v2/create   {pin, amount, callback, invoice_id} -> transid
  GET  https://panel.aqayepardakht.ir/startpay/{transid}           browser checkout
  POST https://panel.aqayepardakht.ir/api/v2/verify   {pin, amount, transid} -> code

Amounts are Toman on both calls; PGClockBot stores Toman, so nothing is converted. In
sandbox mode the pin is the literal ``sandbox`` and the checkout path gains ``/sandbox``.

Verify code ``1`` is the first confirmation and ``2`` means the transaction was confirmed
before; both mean the money arrived for this exact amount, because the gateway checks
the amount it was sent. The settlement claim, not the gateway, stops a double credit.
Every other answer, a transport error included, leaves the settlement open for retry.
"""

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

_API = "https://panel.aqayepardakht.ir/api/v2"
_START_PAY = "https://panel.aqayepardakht.ir/startpay/{transid}"
_SANDBOX_START_PAY = "https://panel.aqayepardakht.ir/startpay/sandbox/{transid}"
SANDBOX_PIN = "sandbox"
# Codes the verify call returns for a paid transaction: first confirmation, already confirmed.
_PAID_CODES = frozenset({"1", "2"})
# The browser return carries status=1 only when the payer finished at the bank.
_PAID_RETURN_STATUS = "1"
_TRANSID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_DESCRIPTION_MAX = 255
_ERROR = "ارتباط با آقای پرداخت ناموفق بود. دوباره تلاش کنید."
_NOT_PAID = "پرداخت آقای پرداخت هنوز تأیید نشده است."
_NO_PIN = "پین درگاه آقای پرداخت تنظیم نشده است."
_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = route_http_client(ProxyRoute.PAYMENT, timeout=httpx.Timeout(20, connect=10), follow_redirects=False)
    return _client


def _code(data: dict[str, Any]) -> str:
    """The response ``code`` as text; the gateway sends it as a string or a number."""
    raw = data.get("code")
    if isinstance(raw, bool) or raw is None:
        return ""
    return str(raw).strip()


def _checkout(data: dict[str, Any], *, sandbox: bool) -> CheckoutResult:
    transid = data.get("transid")
    if data.get("status") != "success" or not isinstance(transid, str) or not _TRANSID.fullmatch(transid):
        logger.warning(
            "Aqayepardakht rejected create code=%s fields=%r", _code(data) or "-", response_field_names(data)
        )
        raise ValueError(_ERROR)
    template = _SANDBOX_START_PAY if sandbox else _START_PAY
    return CheckoutResult(external_ref=transid, checkout_url=template.format(transid=transid))


class AqayepardakhtAdapter:
    name = "aqayepardakht"

    def __init__(self, *, pin: str, sandbox: bool = False) -> None:
        self.sandbox = bool(sandbox)
        self._pin = SANDBOX_PIN if self.sandbox else (pin or "").strip()

    def _require_pin(self) -> None:
        if not self._pin or not self._pin.isascii() or not self._pin.isprintable():
            raise ValueError(_NO_PIN)

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            response = await _http().post(f"{_API}/{path}", json=body)
        except httpx.HTTPError as exc:
            logger.warning("Aqayepardakht %s failed (%s)", path, type(exc).__name__)
            raise ValueError(_ERROR) from None
        try:
            data = response.json()
        except ValueError:
            logger.warning("Aqayepardakht %s returned non-JSON status=%s", path, response.status_code)
            raise ValueError(_ERROR) from None
        if not isinstance(data, dict):
            raise ValueError(_ERROR)
        return data

    async def create_checkout(self, req: CheckoutRequest) -> CheckoutResult:
        self._require_pin()
        if req.currency != "IRT" or type(req.amount) is not int or req.amount <= 0:
            raise ValueError(_ERROR)
        data = await self._post(
            "create",
            {
                "pin": self._pin,
                "amount": req.amount,
                "callback": req.callback_url,
                "invoice_id": str(req.settlement_id),
                "description": (req.description or f"payment #{req.payment_id}")[:_DESCRIPTION_MAX],
            },
        )
        return _checkout(data, sandbox=self.sandbox)

    async def verify(
        self,
        *,
        external_ref: str,
        amount: int,
        callback_params: dict[str, Any],
        expected_invoice_id: int | None = None,
    ) -> VerifyResult:
        if not self._pin or not _TRANSID.fullmatch(external_ref or ""):
            return VerifyResult(False, external_ref, message=_NO_PIN if not self._pin else _ERROR)
        # A browser return without status=1 means the payer left the bank page; the poller
        # sends no status and so always asks the gateway.
        status = callback_params.get("status")
        if status is not None and str(status).strip() != _PAID_RETURN_STATUS:
            return VerifyResult(False, external_ref, message=_NOT_PAID)
        try:
            data = await self._post("verify", {"pin": self._pin, "amount": int(amount), "transid": external_ref})
        except ValueError as exc:
            return VerifyResult(False, external_ref, message=str(exc))
        code = _code(data)
        if code not in _PAID_CODES:
            logger.info("Aqayepardakht verify not paid code=%s", code or "-")
            return VerifyResult(False, external_ref, message=_NOT_PAID)
        return VerifyResult(True, external_ref, amount=int(amount), message="verified")
