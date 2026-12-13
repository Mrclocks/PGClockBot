"""AtlasPay orders. Only a server-side verify can authorize delivery."""

from __future__ import annotations

import json
import logging
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import httpx

from app.services.payment_providers.base import CheckoutRequest, CheckoutResult, VerifyResult

logger = logging.getLogger(__name__)
_URL = "https://api.atlaspay.space/api/v1/orders"
_BOT = "https://t.me/atlaspaybot"
_ERROR = "ارتباط با اطلس‌پی ناموفق بود. دوباره تلاش کنید."
_MIN_TOMAN = 50_000
_MAX_TOMAN = 2_000_000
_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(15, connect=5), follow_redirects=False)
    return _client


def positive(value: object) -> int:
    if type(value) is int and 0 < value < 10**20:
        return value
    if isinstance(value, str) and re.fullmatch("[0-9]{1,20}", value):
        return int(value)
    return 0


def saved_order(payload: str | None) -> dict[str, Any]:
    try:
        data = json.loads(payload or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def deadline(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else None


def _link(value: object, prefix: str) -> str:
    if (
        isinstance(value, str)
        and value.startswith(prefix)
        and re.fullmatch("[a-zA-Z0-9_-]{1,128}", value[len(prefix) :])
    ):
        return value
    return ""


def receipt_link(value: object, ref: str) -> str:
    return _link(value, f"{_BOT}?start=r_{ref}_")


@dataclass(frozen=True, repr=False)
class Card:
    number: str
    holder: str
    bank: str


@dataclass(frozen=True)
class AtlasCheckout(CheckoutResult):
    # Transient, never part of provider_payload.
    card: Card | None = field(default=None, repr=False)


def _direct_card(data: dict[str, Any]) -> Card | None:
    number = data.get("cardNumber")
    if not isinstance(number, str) or not re.fullmatch("[0-9]{16}", number):
        return None
    return Card(number, str(data.get("cardHolderName") or "")[:100], str(data.get("bankName") or "")[:100])


def _checkout(data: dict[str, Any], merchant: str, amount: int) -> AtlasCheckout:
    ref = positive(data.get("orderId"))
    total = positive(data.get("totalAmountToman"))
    tracking = data.get("trackingCode")
    expires = deadline(data.get("paymentDeadlineAt"))
    link = _link(data.get("customerStartLink"), f"{_BOT}/pay?startapp=order_{ref}_")
    if (
        not ref
        or not link
        or total < amount
        or data.get("success") is False
        or not isinstance(tracking, str)
        or not re.fullmatch("[a-zA-Z0-9_-]{1,128}", tracking)
        or not expires
        or expires <= datetime.now(timezone.utc)
    ):
        logger.warning("AtlasPay invalid checkout response")
        raise ValueError(_ERROR)
    receipt = receipt_link(data.get("receiptBotLink"), str(ref))
    if data.get("receiptBotLink") and not receipt:
        logger.warning("AtlasPay invalid receipt link")
        raise ValueError(_ERROR)
    raw = {
        "merchant": merchant,
        "base": amount,
        "total": total,
        "tracking": tracking,
        "deadline": expires.isoformat(),
        "receipt": receipt,
    }
    return AtlasCheckout(str(ref), link, raw, _direct_card(data))


def _paid(data: dict[str, Any], saved: dict[str, Any], ref: str, amount: int, *, inquiry: bool = False) -> VerifyResult:
    if (
        data.get("success") is not True
        or (not inquiry and data.get("paid") is not True)
        or data.get("status") not in ("confirmed", "settled")
    ):
        return VerifyResult(False, ref, message="پرداخت اطلس‌پی هنوز تأیید نشده است.")
    if (
        str(positive(data.get("id"))) != ref
        or not saved.get("tracking")
        or not saved.get("merchant")
        or data.get("merchantOrderRef") != saved["merchant"]
        or data.get("trackingCode", saved.get("tracking")) != saved.get("tracking")
    ):
        return VerifyResult(False, ref, review_reason="invoice_mismatch")
    tracking = str(saved["tracking"])
    actual = positive(data.get("actualReceivedAmountToman"))
    if data.get("requiresManualDelivery") is not False:
        return VerifyResult(False, ref, amount=actual or None, reference=tracking, review_reason="atlas_manual")
    if (
        saved.get("base") != amount
        or positive(data.get("totalAmountToman")) != saved.get("total")
        or positive(data.get("baseAmountToman", amount)) != amount
        or (data.get("actualReceivedAmountToman") is not None and actual != saved.get("total"))
    ):
        return VerifyResult(False, ref, amount=actual or None, reference=tracking, review_reason="amount_mismatch")
    return VerifyResult(True, ref, amount=amount, reference=tracking)


class AtlasPayAdapter:
    name = "atlaspay"

    def __init__(self, *, api_key: str, payload: str | None = None) -> None:
        self._key = api_key.strip()
        self._saved = saved_order(payload)

    async def _request(
        self, suffix: str, body: dict[str, Any] | None = None, *, inquiry: bool = False
    ) -> dict[str, Any]:
        if not self._key or not self._key.isascii() or not self._key.isprintable():
            raise ValueError("کلید اطلس‌پی تنظیم نشده یا نامعتبر است.")
        try:
            headers = {"X-API-Key": self._key}
            if inquiry:
                response = await _http().get(_URL + suffix, headers=headers)
            else:
                response = await _http().post(_URL + suffix, headers=headers, json=body)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as exc:
            logger.warning("AtlasPay HTTP status=%s", exc.response.status_code)
            raise ValueError(_ERROR) from None
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("AtlasPay request failed (%s)", type(exc).__name__)
            raise ValueError(_ERROR) from None
        if not isinstance(data, dict):
            raise ValueError(_ERROR)
        return data

    async def create_checkout(self, req: CheckoutRequest) -> CheckoutResult:
        if req.currency != "IRT" or type(req.amount) is not int or not _MIN_TOMAN <= req.amount <= _MAX_TOMAN:
            raise ValueError("مبلغ اطلس‌پی باید بین ۵۰٬۰۰۰ و ۲٬۰۰۰٬۰۰۰ تومان باشد.")
        buyer = positive(req.metadata.get("telegram_id"))
        if not buyer:
            raise ValueError("برای پرداخت اطلس‌پی شناسهٔ تلگرام خریدار لازم است.")
        merchant = f"pg-{req.settlement_id}-{secrets.token_hex(8)}"
        data = await self._request(
            "", {"merchantOrderRef": merchant, "baseAmountToman": req.amount, "customerTelegramId": buyer}
        )
        return _checkout(data, merchant, req.amount)

    async def verify(
        self, *, external_ref: str, amount: int, callback_params: dict[str, Any], expected_invoice_id: int | None = None
    ) -> VerifyResult:
        if not re.fullmatch("[1-9][0-9]{0,19}", external_ref):
            return VerifyResult(False, external_ref, message=_ERROR)
        try:
            data = await self._request(f"/{external_ref}/verify")
            # The short Verify example omits merchantOrderRef. Recover it only from
            # the authenticated order endpoint, never from a customer callback.
            if data.get("success") is True and data.get("paid") is True and "merchantOrderRef" not in data:
                order = await self._request(f"/{external_ref}", inquiry=True)
                check = _paid(order, self._saved, external_ref, amount, inquiry=True)
                if not check.ok:
                    return check
                data["merchantOrderRef"] = order["merchantOrderRef"]
        except ValueError as exc:
            return VerifyResult(False, external_ref, message=str(exc))
        return _paid(data, self._saved, external_ref, amount)
