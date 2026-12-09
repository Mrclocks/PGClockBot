"""TonPays adapter tests — all network calls are mocked, no real DNS or HTTP."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import unittest
from unittest.mock import patch

import httpx

from app.services.payment_providers.base import CheckoutRequest
from app.services.payment_providers.tonpays import (
    TonPaysAdapter,
    verify_tonpays_webhook,
)


BOT_LINK = "https://t.me/TonPaysInvoiceBot?start=inv_tp-777"
WEB_LINK = "https://pay.tonpays.online/i/tp-777?p=abc123"


def _response(payload: dict, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=payload, request=httpx.Request("GET", "https://tonpays.online"))


class TonPaysVerifyTests(unittest.IsolatedAsyncioTestCase):
    """Verify only succeeds for explicitly paid + completed invoices."""

    async def _verify_with(self, payload: dict) -> object:
        transport = httpx.MockTransport(lambda request: _response(payload))
        client = httpx.AsyncClient(transport=transport)
        adapter = TonPaysAdapter(api_key="key", webhook_secret="secret")
        with patch("app.services.payment_providers.tonpays._http", return_value=client):
            return await adapter.verify(
                external_ref="inv-123",
                amount=70_000,
                callback_params={},
                expected_invoice_id=None,
            )

    async def test_paid_completed_invoice_verifies(self) -> None:
        result = await self._verify_with(
            {"data": {"status": "completed", "paid": True, "request_amount": 70_000, "final_amount": 70_037, "invoice_id": "inv-123"}}
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.amount, 70_000)

    async def test_pending_invoice_is_not_verified(self) -> None:
        result = await self._verify_with(
            {"data": {"status": "pending", "paid": False, "request_amount": 70_000, "final_amount": 70_037}}
        )
        self.assertFalse(result.ok)
        self.assertFalse(result.review_reason)

    async def test_expired_invoice_is_not_verified(self) -> None:
        result = await self._verify_with(
            {"data": {"status": "expired", "paid": False, "request_amount": 70_000, "final_amount": 70_037}}
        )
        self.assertFalse(result.ok)
        self.assertFalse(result.review_reason)

    async def test_canceled_invoice_is_not_verified(self) -> None:
        result = await self._verify_with(
            {"data": {"status": "canceled", "paid": False, "request_amount": 70_000, "final_amount": 70_037}}
        )
        self.assertFalse(result.ok)
        self.assertFalse(result.review_reason)

    async def test_unknown_status_is_not_verified(self) -> None:
        result = await self._verify_with(
            {"data": {"status": "unknown", "paid": True, "request_amount": 70_000, "final_amount": 70_037}}
        )
        self.assertFalse(result.ok)
        self.assertFalse(result.review_reason)

    async def test_amount_mismatch_is_rejected(self) -> None:
        result = await self._verify_with(
            {"data": {"status": "completed", "paid": True, "request_amount": 50_000, "final_amount": 50_041}}
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.review_reason, "amount_mismatch")
        self.assertEqual(result.amount, 50_000)

    async def test_network_error_leaves_settlement_open(self) -> None:
        def raise_error(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("offline")

        client = httpx.AsyncClient(transport=httpx.MockTransport(raise_error))
        adapter = TonPaysAdapter(api_key="key", webhook_secret="secret")
        with patch("app.services.payment_providers.tonpays._http", return_value=client):
            result = await adapter.verify(
                external_ref="inv-123",
                amount=70_000,
                callback_params={},
                expected_invoice_id=None,
            )
        self.assertFalse(result.ok)

    async def test_paid_int_one_is_accepted(self) -> None:
        """Some providers send paid as 1 rather than true."""
        result = await self._verify_with(
            {"data": {"status": "completed", "paid": 1, "request_amount": 70_000, "final_amount": 70_037}}
        )
        self.assertTrue(result.ok)

    async def test_paid_string_one_is_accepted(self) -> None:
        result = await self._verify_with(
            {"data": {"status": "completed", "paid": "1", "request_amount": 70_000, "final_amount": 70_037}}
        )
        self.assertTrue(result.ok)

    async def test_paid_zero_is_not_verified(self) -> None:
        result = await self._verify_with(
            {"data": {"status": "completed", "paid": 0, "request_amount": 70_000, "final_amount": 70_037}}
        )
        self.assertFalse(result.ok)
        self.assertFalse(result.review_reason)

    async def test_success_only_without_paid_is_not_verified(self) -> None:
        """A successful API lookup does not mean the invoice was paid."""
        result = await self._verify_with({"success": True, "request_amount": 70_000, "final_amount": 70_037})
        self.assertFalse(result.ok)

    async def test_empty_body_is_not_verified(self) -> None:
        result = await self._verify_with({})
        self.assertFalse(result.ok)

    async def test_more_amount_is_rejected(self) -> None:
        result = await self._verify_with(
            {"data": {"status": "completed", "paid": True, "request_amount": 90_000, "final_amount": 90_012}}
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.review_reason, "amount_mismatch")

    async def test_zero_amount_is_not_verified(self) -> None:
        result = await self._verify_with(
            {"data": {"status": "completed", "paid": True, "request_amount": 0, "final_amount": 0}}
        )
        self.assertFalse(result.ok)


class TonPaysWebhookTests(unittest.IsolatedAsyncioTestCase):
    """Webhook verification: optional secret, HMAC, replay protection."""

    def _signed(self, body: bytes, secret: str, *, offset: int = 0) -> str:
        ts = int(time.time()) + offset
        msg = f"{ts}.".encode() + body
        sig = hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()
        return f"t={ts},v1={sig}"

    async def test_no_secret_skips_verification(self) -> None:
        result = await verify_tonpays_webhook(
            api_key="key", webhook_secret="", body=b"{}", signature="anything"
        )
        self.assertIsNone(result)

    async def test_valid_webhook_returns_none_proceed_to_verify(self) -> None:
        """Valid signature + completed event returns None: caller must call verify() for amount check."""
        body = b'{"event":"invoice.completed","paid":true,"status":"completed","invoice_id":"inv-1"}'
        signature = self._signed(body, "secret")
        result = await verify_tonpays_webhook(
            api_key="key", webhook_secret="secret", body=body, signature=signature
        )
        self.assertIsNone(result)

    async def test_invalid_signature_is_rejected(self) -> None:
        result = await verify_tonpays_webhook(
            api_key="key", webhook_secret="secret", body=b"{}", signature="t=1,v1=bad"
        )
        self.assertIsNotNone(result)
        self.assertFalse(result.ok)

    async def test_replay_is_rejected(self) -> None:
        body = b'{"event":"invoice.completed","paid":true,"status":"completed"}'
        signature = self._signed(body, "secret", offset=-400)
        result = await verify_tonpays_webhook(
            api_key="key", webhook_secret="secret", body=body, signature=signature
        )
        self.assertIsNotNone(result)
        self.assertFalse(result.ok)

    async def test_non_completed_event_is_ignored(self) -> None:
        body = b'{"event":"invoice.expired","paid":false,"status":"expired"}'
        signature = self._signed(body, "secret")
        result = await verify_tonpays_webhook(
            api_key="key", webhook_secret="secret", body=body, signature=signature
        )
        self.assertIsNone(result)

    async def test_invalid_json_is_rejected(self) -> None:
        body = b"not json"
        signature = self._signed(body, "secret")
        result = await verify_tonpays_webhook(
            api_key="key", webhook_secret="secret", body=body, signature=signature
        )
        self.assertIsNotNone(result)
        self.assertFalse(result.ok)

    async def test_malformed_signature_is_rejected(self) -> None:
        result = await verify_tonpays_webhook(
            api_key="key", webhook_secret="secret", body=b"{}", signature="garbage"
        )
        self.assertIsNotNone(result)
        self.assertFalse(result.ok)

    async def test_webhook_paid_int_one_returns_none_proceed_to_verify(self) -> None:
        """Webhook with paid: 1 (int) returns None like paid: true - caller must call verify()."""
        body = b'{"event":"invoice.completed","paid":1,"status":"completed","invoice_id":"inv-1"}'
        signature = self._signed(body, "secret")
        result = await verify_tonpays_webhook(
            api_key="key", webhook_secret="secret", body=body, signature=signature
        )
        self.assertIsNone(result)




class TonPaysCheckoutTests(unittest.IsolatedAsyncioTestCase):
    """Checkout creates a safe invoice and returns a TonPays URL."""

    async def test_checkout_creates_invoice(self) -> None:
        transport = httpx.MockTransport(
            lambda request: _response({"invoice_id": "inv-1", "status": "pending", "invoice_url": BOT_LINK})
        )
        client = httpx.AsyncClient(transport=transport)
        adapter = TonPaysAdapter(api_key="key", webhook_secret="secret")
        with patch("app.services.payment_providers.tonpays._http", return_value=client):
            req = CheckoutRequest(
                settlement_id=1,
                payment_id=1,
                amount=70_000,
                currency="IRT",
                description="test",
                callback_url="https://bot.test/pay",
                return_url="https://bot.test/return",
                metadata={},
            )
            result = await adapter.create_checkout(req)
        self.assertEqual(result.external_ref, "inv-1")
        self.assertEqual(result.checkout_url, BOT_LINK)
        self.assertNotIn("raw", result.raw or {})

    async def test_non_https_callback_is_rejected(self) -> None:
        adapter = TonPaysAdapter(api_key="key", webhook_secret="secret")
        req = CheckoutRequest(
            settlement_id=1,
            payment_id=1,
            amount=70_000,
            currency="IRT",
            description="test",
            callback_url="http://bot.test/pay",
            return_url="https://bot.test/return",
            metadata={},
        )
        with self.assertRaises(ValueError):
            await adapter.create_checkout(req)

    async def test_userinfo_callback_is_rejected(self) -> None:
        adapter = TonPaysAdapter(api_key="key", webhook_secret="secret")
        req = CheckoutRequest(
            settlement_id=1,
            payment_id=1,
            amount=70_000,
            currency="IRT",
            description="test",
            callback_url="https://user:pass@evil.test/pay",
            return_url="https://bot.test/return",
            metadata={},
        )
        with self.assertRaises(ValueError):
            await adapter.create_checkout(req)


class TonPaysOrderIdTests(unittest.IsolatedAsyncioTestCase):
    """Our order id and the gateway's invoice id are separate values (as SunPay's token)."""

    PAID = {"status": "completed", "paid": True, "request_amount": 70_000, "final_amount": 70_037, "invoice_id": "tp-777"}

    async def _checkout(self, sent: list[dict], links: dict | None = None, settlement_id: int = 42) -> object:
        created = {"invoice_id": "tp-777", "status": "pending", "request_amount": 70_000, "final_amount": 70_037}
        created.update({"invoice_url": BOT_LINK, "web_invoice_url": WEB_LINK} if links is None else links)

        def handler(request: httpx.Request) -> httpx.Response:
            sent.append(json.loads(request.content))
            return _response(created, status=201)

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        adapter = TonPaysAdapter(api_key="key")
        req = CheckoutRequest(
            settlement_id=settlement_id,
            payment_id=1,
            amount=70_000,
            currency="IRT",
            description="test",
            callback_url="https://bot.test/pay",
            return_url="https://bot.test/pay",
            metadata={},
        )
        with patch("app.services.payment_providers.tonpays._http", return_value=client):
            return await adapter.create_checkout(req)

    async def _verify(self, data: dict, expected: str | None) -> object:
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: _response({"data": data})))
        adapter = TonPaysAdapter(api_key="key")
        with patch("app.services.payment_providers.tonpays._http", return_value=client):
            return await adapter.verify(
                external_ref="tp-777", amount=70_000, callback_params={}, expected_invoice_id=expected
            )

    async def test_checkout_sends_our_order_id_and_keeps_the_gateway_invoice_id(self) -> None:
        sent: list[dict] = []
        result = await self._checkout(sent)
        [payload] = sent
        self.assertNotIn("invoice_id", payload)
        self.assertTrue(payload["order_id"].startswith("42-"))
        self.assertEqual(result.raw["merchant_ref"], payload["order_id"])
        self.assertEqual(result.external_ref, "tp-777")
        self.assertEqual(result.checkout_url, WEB_LINK)

    async def test_without_a_web_link_the_telegram_invoice_link_is_used(self) -> None:
        result = await self._checkout([], links={"invoice_url": BOT_LINK})
        self.assertEqual(result.checkout_url, BOT_LINK)

    async def test_a_link_outside_tonpays_is_refused(self) -> None:
        for links in (
            {"web_invoice_url": "https://evil.test/i/tp-777"},
            {"invoice_url": "https://t.me/SomeOtherBot?start=x"},
            {"web_invoice_url": "http://pay.tonpays.online/i/tp-777"},
            {},
        ):
            with self.subTest(links=links), self.assertRaises(ValueError):
                await self._checkout([], links=links)

    async def test_order_id_fits_the_twenty_character_limit(self) -> None:
        sent: list[dict] = []
        await self._checkout(sent, settlement_id=2**62)
        self.assertLessEqual(len(sent[0]["order_id"]), 20)

    async def test_paid_invoice_with_unique_extra_toman_verifies_on_the_requested_amount(self) -> None:
        result = await self._verify({**self.PAID, "final_amount": 70_037}, None)
        self.assertTrue(result.ok)
        self.assertEqual(result.amount, 70_000)

    async def test_each_checkout_attempt_gets_a_new_order_id(self) -> None:
        sent: list[dict] = []
        await self._checkout(sent)
        await self._checkout(sent)
        self.assertNotEqual(sent[0]["order_id"], sent[1]["order_id"])

    async def test_matching_order_id_verifies_although_the_invoice_ids_differ(self) -> None:
        result = await self._verify({**self.PAID, "order_id": "42-abcd1234"}, "42-abcd1234")
        self.assertTrue(result.ok)

    async def test_another_order_id_goes_to_review(self) -> None:
        result = await self._verify({**self.PAID, "order_id": "43-ffff0000"}, "42-abcd1234")
        self.assertFalse(result.ok)
        self.assertEqual(result.review_reason, "invoice_mismatch")

    async def test_no_echoed_order_id_relies_on_the_stored_invoice_lookup(self) -> None:
        result = await self._verify(dict(self.PAID), "42-abcd1234")
        self.assertTrue(result.ok)


if __name__ == "__main__":
    unittest.main()


