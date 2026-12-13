"""AbanGateway contract, signed webhook and shop-scoped settlement with a simulated API."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.settlement_pages import register_settlement_pages
from app.db.models import BotUser, Payment, PaymentMethod, PaymentSettlement, PaymentStatus, SettlementStatus
from app.services.payment_providers import abangateway, get_psp_adapter
from app.services.payment_providers.abangateway import AbanGatewayAdapter
from app.services.payment_providers.base import CheckoutRequest
from app.services.payment_settlement import (
    _psp_poll_callback_params,
    complete_psp_return,
    create_psp_checkout,
    poll_psp_settlements,
)
from app.services.psp_settlement_review import is_in_review
from app.services.users import clear_settings_cache, set_settings_bulk
from app.services.wallet import get_wallet_balance
from tests.postgres_support import PostgresTestCase, add_shop_users

LIVE_KEY = "ag_live_" + "a2" * 24
TEST_KEY = "ag_test_" + "b3" * 24
INVOICE = "inv_9fk2m4qx7t3p8wzy1a6b"
AMOUNT = 599000
RIALS = AMOUNT * 10
CALLBACK = "https://bot.test/payments/settlement/psp/abangateway/return/5"
PENDING = {
    "invoice_id": INVOICE,
    "status": "pending",
    "amount_rial": RIALS,
    "payable_rial": RIALS + 3240,
    "payable_toman": AMOUNT + 324,
    "fee_rial": 40000,
    "order_id": "pgc-5-0a1b2c3d",
    "card_number": "6037991234567890",
    "payment_url": f"https://abangateway.ir/pay/{INVOICE}",
    "is_test": False,
}
PAID = {**PENDING, "status": "paid", "paid_at": "2026-08-17T13:58:02+00:00"}
VERIFIED = {"verified": True, "invoice_id": INVOICE, "order_id": "pgc-5-0a1b2c3d", "amount_rial": RIALS}
SECRET = "whsec_shop_signing_key"


def _request(amount: object = AMOUNT, currency: str = "IRT", callback: str = CALLBACK) -> CheckoutRequest:
    return CheckoutRequest(5, 9, amount, currency, "order-payment-9", callback, callback, {})  # type: ignore[arg-type]


def _resp(status: int, body: object) -> httpx.Response:
    return httpx.Response(status, json=body, request=httpx.Request("GET", "https://api.abangateway.ir"))


def _error(status: int, code: str) -> httpx.Response:
    return _resp(status, {"error": {"code": code, "message": "x"}})


@pytest.mark.parametrize(
    "key, valid",
    [
        (LIVE_KEY, True),
        (TEST_KEY, True),
        ("ag_live_" + "a" * 47, False),
        ("ag_live_" + "A" * 48, False),
        ("ag_live_" + "1" * 48, False),
        ("ag_prod_" + "a" * 48, False),
        ("", False),
    ],
)
def test_key_shape(key: str, valid: bool) -> None:
    assert abangateway.is_valid_key(key) is valid


@pytest.mark.parametrize(
    "change",
    [
        {"status": "paid"},
        {"amount_rial": RIALS + 3240},
        {"amount_rial": str(RIALS)},
        {"invoice_id": "inv_other/../x"},
        {"is_test": True},
        {"payment_url": f"https://abangateway.ir.evil.test/pay/{INVOICE}"},
        {"payment_url": "https://abangateway.ir/pay/inv_someoneelse"},
    ],
)
def test_reject_unusable_invoice(change: dict) -> None:
    with pytest.raises(ValueError):
        abangateway._checkout({**PENDING, **change}, rials=RIALS, test_key=False)


def test_checkout_keeps_no_card_details() -> None:
    result = abangateway._checkout(PENDING, rials=RIALS, test_key=False)
    assert result.external_ref == INVOICE
    assert result.checkout_url == f"https://abangateway.ir/pay/{INVOICE}"
    assert result.raw is None


def test_signature_matches_documented_fixture() -> None:
    # Fixture published with the provider's PHP package (tests/fixtures/webhook-paid.json).
    body = (
        '{"event":"invoice.paid","invoice_id":"inv_9fk2m4qx7t3p8wzy1a6b","order_id":"ORD-1043#2",'
        '"amount_rial":5990000,"payable_rial":5993240,"fee_rial":40000,"status":"paid","is_test":false,'
        '"paid_at":"2026-08-17T13:58:02+00:00","metadata":{"customer":"u_882","note":"سفارش آزمایشی"}}'
    ).encode()
    secret = "whsec_fixture_not_a_real_secret_0123456789"
    signature = "1bbad99a8f127712aa839536232259b64b7c0961d80c964c2c4a09a653db91f9"
    assert abangateway.webhook_signature_valid(secret=secret, body=body, signature=signature)
    assert abangateway.webhook_signature_valid(secret=secret, body=body, signature=signature.upper())
    assert not abangateway.webhook_signature_valid(secret=secret, body=body + b" ", signature=signature)
    assert not abangateway.webhook_signature_valid(secret="", body=body, signature=signature)
    assert not abangateway.webhook_signature_valid(secret=secret, body=body, signature="")


def test_registry_builds_adapter() -> None:
    adapter = get_psp_adapter("abangateway", ui={"psp_merchant_id": LIVE_KEY}, public_base_url="https://bot.test")
    assert isinstance(adapter, AbanGatewayAdapter)


class AbanGatewayAdapterTests(IsolatedAsyncioTestCase):
    async def test_create_sends_rials_and_a_fresh_order_id(self) -> None:
        bodies: list[dict] = []

        def api(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.headers["Authorization"], f"Bearer {LIVE_KEY}")
            self.assertEqual(str(request.url), "https://api.abangateway.ir/api/v1/invoices")
            bodies.append(json.loads(request.content))
            return httpx.Response(201, json=PENDING)

        async with httpx.AsyncClient(transport=httpx.MockTransport(api)) as client:
            with patch.object(abangateway, "_http", return_value=client):
                for _ in range(2):
                    result = await AbanGatewayAdapter(api_key=LIVE_KEY).create_checkout(_request())
        self.assertEqual(result.external_ref, INVOICE)
        self.assertEqual(bodies[0]["amount_rial"], RIALS)
        self.assertEqual(bodies[0]["callback_url"], CALLBACK)
        self.assertEqual(bodies[0]["return_url"], CALLBACK)
        self.assertTrue(bodies[0]["order_id"].startswith("pgc-5-"))
        self.assertNotEqual(bodies[0]["order_id"], bodies[1]["order_id"])

    async def test_invalid_checkout_never_contacts_api(self) -> None:
        with patch.object(abangateway, "_http") as client:
            for key, req in (
                ("", _request()),
                ("ag_live_short", _request()),
                (LIVE_KEY, _request(currency="IRR")),
                (LIVE_KEY, _request(amount=0)),
                (LIVE_KEY, _request(amount=True)),
                (LIVE_KEY, _request(callback="http://bot.test/return")),
            ):
                with self.subTest(key=key, req=req), self.assertRaises(ValueError):
                    await AbanGatewayAdapter(api_key=key).create_checkout(req)
            client.assert_not_called()

    async def test_create_errors_are_logged_without_values(self) -> None:
        for response in (_error(402, "insufficient_fee_wallet"), _error(503, "capacity_full")):
            with self.subTest(status=response.status_code), patch.object(abangateway, "_http") as client:
                client.return_value.request = AsyncMock(return_value=response)
                with self.assertLogs(abangateway.logger, "WARNING") as logs, self.assertRaises(ValueError):
                    await AbanGatewayAdapter(api_key=LIVE_KEY).create_checkout(_request())
                self.assertIn(str(response.status_code), logs.output[0])
                self.assertNotIn(LIVE_KEY, "".join(logs.output))

    async def _verify(self, invoice: httpx.Response, confirm: httpx.Response | None = None, *, key: str = LIVE_KEY):
        with patch.object(abangateway, "_http") as client:
            client.return_value.request = AsyncMock(side_effect=[invoice] + ([confirm] if confirm else []))
            result = await AbanGatewayAdapter(api_key=key).verify(
                external_ref=INVOICE, amount=AMOUNT, callback_params={"status": "paid", "amount_rial": "1"}
            )
            calls = [(c.args[0], c.args[1]) for c in client.return_value.request.await_args_list]
        return result, calls

    async def test_paid_invoice_is_read_then_verified_once(self) -> None:
        result, calls = await self._verify(_resp(200, PAID), _resp(200, VERIFIED))
        self.assertTrue(result.ok)
        self.assertEqual(result.amount, AMOUNT)
        self.assertEqual(result.paid_at, PAID["paid_at"])
        self.assertEqual(
            calls,
            [
                ("GET", f"https://api.abangateway.ir/api/v1/invoices/{INVOICE}"),
                ("POST", f"https://api.abangateway.ir/api/v1/invoices/{INVOICE}/verify"),
            ],
        )

    async def test_already_verified_counts_as_paid(self) -> None:
        result, _ = await self._verify(_resp(200, PAID), _error(409, "already_verified"))
        self.assertTrue(result.ok)

    async def test_other_verify_answers_stay_open(self) -> None:
        for confirm in (
            _error(402, "not_yet_paid"),
            _error(409, "invoice_not_payable"),
            _error(429, "rate_limited"),
            _resp(200, {**VERIFIED, "verified": False}),
            httpx.Response(200, text="<html>", request=httpx.Request("POST", "https://api.abangateway.ir")),
        ):
            with self.subTest(status=confirm.status_code):
                result, _ = await self._verify(_resp(200, PAID), confirm)
                self.assertFalse(result.ok)
                self.assertFalse(result.review_reason)

    async def test_unpaid_states_never_call_verify(self) -> None:
        for status in ("pending", "partially_paid", "expired", "cancelled"):
            with self.subTest(status=status):
                result, calls = await self._verify(_resp(200, {**PAID, "status": status}))
                self.assertFalse(result.ok)
                self.assertEqual(len(calls), 1)

    async def test_test_invoice_never_settles_with_live_key(self) -> None:
        result, calls = await self._verify(_resp(200, {**PAID, "is_test": True}))
        self.assertFalse(result.ok)
        self.assertEqual(len(calls), 1)
        result, _ = await self._verify(_resp(200, {**PAID, "is_test": True}), _resp(200, VERIFIED), key=TEST_KEY)
        self.assertTrue(result.ok)

    async def test_paid_mismatch_goes_to_review(self) -> None:
        for invoice, confirm, reason in (
            (_resp(200, {**PAID, "amount_rial": RIALS + 10}), None, "amount_mismatch"),
            (_resp(200, {**PAID, "amount_rial": str(RIALS)}), None, "amount_mismatch"),
            (_resp(200, {**PAID, "invoice_id": "inv_other"}), None, "invoice_mismatch"),
            (_resp(200, PAID), _resp(200, {**VERIFIED, "amount_rial": RIALS - 10}), "amount_mismatch"),
            (_resp(200, PAID), _resp(200, {**VERIFIED, "invoice_id": "inv_other"}), "invoice_mismatch"),
        ):
            with self.subTest(reason=reason):
                result, _ = await self._verify(invoice, confirm)
                self.assertFalse(result.ok)
                self.assertEqual(result.review_reason, reason)

    async def test_inquiry_failures_stay_retryable(self) -> None:
        for invoice in (_error(404, "invoice_not_found"), _error(500, "server"), _error(429, "rate_limited")):
            with self.subTest(status=invoice.status_code):
                result, _ = await self._verify(invoice)
                self.assertFalse(result.ok)
                self.assertFalse(result.review_reason)
        with patch.object(abangateway, "_http") as client:
            client.return_value.request = AsyncMock(side_effect=httpx.ReadTimeout("timeout"))
            result = await AbanGatewayAdapter(api_key=LIVE_KEY).verify(
                external_ref=INVOICE, amount=AMOUNT, callback_params={}
            )
            self.assertFalse(result.ok)
            self.assertFalse(result.review_reason)

    async def test_malformed_reference_never_contacts_api(self) -> None:
        with patch.object(abangateway, "_http") as client:
            result = await AbanGatewayAdapter(api_key=LIVE_KEY).verify(
                external_ref="../invoices", amount=AMOUNT, callback_params={}
            )
            self.assertFalse(result.ok)
            client.assert_not_called()


class AbanGatewaySettlementTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        await add_shop_users(self.Session, 9401, 9402)
        self.invoice = PAID
        self.confirm = _resp(200, VERIFIED)
        self.verify_posts = 0
        client = httpx.AsyncClient(transport=httpx.MockTransport(self._api))
        self.addAsyncCleanup(client.aclose)
        for stub in (
            patch.object(abangateway, "_http", return_value=client),
            patch("app.services.public_https.https_public_base", return_value="https://bot.test"),
            patch("app.services.payment_settlement.notify_after_settlement", AsyncMock()),
            patch("app.services.payment_settlement.deliver_psp_once", AsyncMock()),
        ):
            stub.start()
            self.addCleanup(stub.stop)
        gateway = {"id": "aban", "provider": "abangateway", "merchant_id": LIVE_KEY, "webhook_secret": SECRET}
        async with self.Session() as session:
            await set_settings_bulk(
                session, {"psp_gateways": json.dumps([gateway]), "pay_psp_enabled": "1"}, reseller_id=9401
            )
            user = BotUser(telegram_id=7401, username="u", full_name="u", referral_code="aban1", role="user")
            session.add(user)
            await session.flush()
            self.uid = user.id
            payment = Payment(
                user_id=user.id,
                amount=AMOUNT,
                method=PaymentMethod.PSP.value,
                status=PaymentStatus.PENDING.value,
                is_wallet_topup=True,
                wallet_shop_id=9401,
            )
            session.add(payment)
            await session.commit()
            row = await create_psp_checkout(session, payment, reseller_id=9401, gateway_id="aban")
            self.sid = row.id
            self.assertEqual(row.external_ref, INVOICE)
            self.assertNotIn("6037991234567890", row.provider_payload or "")

    def _api(self, request: httpx.Request) -> httpx.Response:
        self.assertEqual(request.headers["Authorization"], f"Bearer {LIVE_KEY}")
        if request.method == "POST" and request.url.path == "/api/v1/invoices":
            body = json.loads(request.content)
            self.assertEqual(body["amount_rial"], RIALS)
            self.assertTrue(body["callback_url"].startswith("https://bot.test/payments/settlement/psp/abangateway/"))
            return httpx.Response(201, json=PENDING)
        if request.method == "GET":
            self.assertEqual(request.url.path, f"/api/v1/invoices/{INVOICE}")
            return httpx.Response(200, json=self.invoice)
        self.assertEqual(request.url.path, f"/api/v1/invoices/{INVOICE}/verify")
        self.verify_posts += 1
        if self.verify_posts > 1:
            return httpx.Response(409, json={"error": {"code": "already_verified", "message": "x"}})
        return self.confirm

    def _args(self) -> dict:
        return dict(provider="abangateway", settlement_id=self.sid, callback_params={"invoice_id": "inv_other"})

    async def test_repeated_check_credits_once_in_own_shop(self) -> None:
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await complete_psp_return(session, reseller_id=9402, **self._args())
            for _ in range(2):
                row = await complete_psp_return(session, reseller_id=9401, **self._args())
                self.assertEqual(row.status, SettlementStatus.SETTLED.value)
            self.assertEqual(row.external_ref, INVOICE)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9401), AMOUNT)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9402), 0)
            self.assertEqual(await get_wallet_balance(session, self.uid), 0)

    async def test_verify_consumed_before_a_crash_still_settles(self) -> None:
        self.verify_posts = 1  # an earlier verify of ours succeeded, then the process stopped
        async with self.Session() as session:
            row = await complete_psp_return(session, reseller_id=9401, **self._args())
            self.assertEqual(row.status, SettlementStatus.SETTLED.value)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9401), AMOUNT)

    async def test_wrong_amount_is_reviewed_not_credited(self) -> None:
        self.invoice = {**PAID, "amount_rial": RIALS - 10}
        async with self.Session() as session:
            row = await complete_psp_return(session, reseller_id=9401, **self._args())
            self.assertTrue(is_in_review(row))
            self.assertEqual(self.verify_posts, 0)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9401), 0)

    async def test_poller_settles_without_webhook(self) -> None:
        async with self.Session() as session:
            row = await session.get(PaymentSettlement, self.sid)
            self.assertEqual(_psp_poll_callback_params(row), {})
            self.assertEqual(await poll_psp_settlements(session), 1)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9401), AMOUNT)

    async def _post_webhook(self, body: bytes, signature: str | None) -> httpx.Response:
        async def get_db() -> AsyncIterator[AsyncSession]:
            async with self.Session() as db:
                yield db

        app = FastAPI()
        register_settlement_pages(app, get_db=get_db)
        headers = {"content-type": "application/json", "x-event": "invoice.paid"}
        if signature is not None:
            headers["x-signature"] = signature
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://bot.test") as client:
            return await client.post(
                f"/payments/settlement/psp/abangateway/return/{self.sid}", content=body, headers=headers
            )

    async def test_signed_webhook_settles(self) -> None:
        body = json.dumps({"event": "invoice.paid", "invoice_id": INVOICE, "status": "paid"}).encode()
        signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
        response = await self._post_webhook(body, signature)
        self.assertEqual(response.status_code, 200)
        async with self.Session() as session:
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9401), AMOUNT)

    async def test_unsigned_or_forged_webhook_is_refused_before_any_call(self) -> None:
        body = json.dumps({"event": "invoice.paid", "invoice_id": INVOICE, "status": "paid"}).encode()
        for signature in (None, "", "0" * 64, hmac.new(b"other", body, hashlib.sha256).hexdigest()):
            with self.subTest(signature=signature):
                response = await self._post_webhook(body, signature)
                self.assertEqual(response.status_code, 401)
        self.assertEqual(self.verify_posts, 0)
        async with self.Session() as session:
            row = await session.get(PaymentSettlement, self.sid)
            self.assertEqual(row.status, SettlementStatus.AWAITING.value)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9401), 0)
