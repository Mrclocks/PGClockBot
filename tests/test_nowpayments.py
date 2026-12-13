"""NOWPayments contract, signed IPN and shop-scoped settlement with a simulated API."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from decimal import Decimal
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.settlement_pages import register_settlement_pages
from app.db.models import BotUser, Payment, PaymentMethod, PaymentSettlement, PaymentStatus, SettlementStatus
from app.services.payment_providers import get_psp_adapter, nowpayments
from app.services.payment_providers.base import CheckoutRequest
from app.services.payment_providers.nowpayments import NowPaymentsAdapter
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

KEY = "NP-API-KEY-0123"
SECRET = "ipn_shop_secret"
INVOICE = "4522625843"
PAYMENT_ID = "5077125051"
ORDER_ID = "pgc-5-0a1b2c3d"
AMOUNT = 1_250_000
CALLBACK = "https://bot.test/payments/settlement/psp/nowpayments/return/5"
INVOICE_URL = f"https://nowpayments.io/payment/?iid={INVOICE}"
FINISHED = {
    "payment_id": int(PAYMENT_ID),
    "invoice_id": int(INVOICE),
    "payment_status": "finished",
    "price_amount": 12.5,
    "price_currency": "usd",
    "pay_amount": 12.61,
    "actually_paid": 12.61,
    "pay_currency": "usdttrc20",
    "order_id": ORDER_ID,
    "updated_at": "2026-12-01T10:00:00.000Z",
}
# Signed by the official SDK's createWebhookSignature with the secret "ipn_fixture_secret".
FIXTURE_BODY = (
    '{"payment_id":5077125051,"invoice_id":4522625843,"payment_status":"finished","pay_address":"TXyz",'
    '"price_amount":12.5,"price_currency":"usd","pay_amount":0.00000012,"actually_paid":3.0,'
    '"pay_currency":"usdttrc20","order_id":"pgc-5-0a1b2c3d","order_description":"سفارش",'
    '"purchase_id":"6084744717","outcome_amount":1e21,"outcome_currency":"usdttrc20",'
    '"fee":{"currency":"usdttrc20","depositFee":0.1,"withdrawalFee":0,"serviceFee":-0.000001},'
    '"updated_at":1700000000000}'
).encode()
FIXTURE_SIGNATURE = (
    "3e6c91ded2b3f3f1f3833a93c4e0948dd289e102fe44c3ed7a3d7053cd38b59a"
    "2a92aac6c27e0ba40a6c2797f9976274ecf3137cd88553cc98a97184a0932c24"
)


def _request(price: object = "12.50", callback: str = CALLBACK) -> CheckoutRequest:
    return CheckoutRequest(5, 9, AMOUNT, "IRT", "order-payment-9", callback, callback, {"price_usd": price})


def _resp(status: int, body: object) -> httpx.Response:
    return httpx.Response(status, json=body, request=httpx.Request("GET", "https://api.nowpayments.io"))


def test_signature_matches_official_sdk() -> None:
    assert nowpayments.ipn_signature_valid(secret="ipn_fixture_secret", body=FIXTURE_BODY, signature=FIXTURE_SIGNATURE)
    upper = FIXTURE_SIGNATURE.upper()
    assert nowpayments.ipn_signature_valid(secret="ipn_fixture_secret", body=FIXTURE_BODY, signature=upper)
    # Key order and spacing do not matter: the signature covers the sorted object.
    fields = list(json.loads(FIXTURE_BODY).items())
    reordered = json.dumps(dict(reversed(fields)), ensure_ascii=False, indent=2).encode()
    assert nowpayments.ipn_signature_valid(secret="ipn_fixture_secret", body=reordered, signature=FIXTURE_SIGNATURE)


@pytest.mark.parametrize(
    "body, secret, signature",
    [
        (FIXTURE_BODY.replace(b'"finished"', b'"finishe"'), "ipn_fixture_secret", FIXTURE_SIGNATURE),
        (FIXTURE_BODY, "other", FIXTURE_SIGNATURE),
        (FIXTURE_BODY, "", FIXTURE_SIGNATURE),
        (FIXTURE_BODY, "ipn_fixture_secret", ""),
        (b"[1,2]", "ipn_fixture_secret", FIXTURE_SIGNATURE),
        (b"not json", "ipn_fixture_secret", FIXTURE_SIGNATURE),
        (b"\xff\xfe", "ipn_fixture_secret", FIXTURE_SIGNATURE),
    ],
)
def test_signature_rejects(body: bytes, secret: str, signature: str) -> None:
    assert not nowpayments.ipn_signature_valid(secret=secret, body=body, signature=signature)


@pytest.mark.parametrize(
    "value, text",
    [(10.0, "10"), (0.1, "0.1"), (1e21, "1e+21"), (1e20, "100000000000000000000"), (1.2e-7, "1.2e-7"),
     (0.000001, "0.000001"), (-2.5, "-2.5"), (0.0, "0"), (float("nan"), "null")],
)
def test_numbers_are_written_like_javascript(value: float, text: str) -> None:
    assert nowpayments._js_number(value) == text


@pytest.mark.parametrize("raw", ["0", "-1", "12.345", "abc", "NaN", "Infinity", None, "1000001"])
def test_bad_dollar_price_is_refused(raw: object) -> None:
    with pytest.raises(ValueError):
        nowpayments.usd_price(raw)


def test_dollar_price_rounds_up_to_the_cent() -> None:
    assert nowpayments.usd_price_for(12_500_000) == Decimal("12.50")
    assert nowpayments.usd_price_for(12_500_001) == Decimal("12.51")


@pytest.mark.parametrize(
    "change",
    [
        {"id": "12a"},
        {"id": True},
        {"order_id": "pgc-5-other"},
        {"invoice_url": f"http://nowpayments.io/payment/?iid={INVOICE}"},
        {"invoice_url": f"https://nowpayments.io.evil.test/payment/?iid={INVOICE}"},
        {"invoice_url": "https://nowpayments.io/payment/?iid=1"},
        {"invoice_url": f"https://x@nowpayments.io/payment/?iid={INVOICE}"},
    ],
)
def test_reject_unusable_invoice(change: dict) -> None:
    data = {"id": INVOICE, "order_id": ORDER_ID, "invoice_url": INVOICE_URL, **change}
    with pytest.raises(ValueError):
        nowpayments._checkout(data, order_id=ORDER_ID, price=Decimal("12.50"))


def test_registry_builds_adapter() -> None:
    adapter = get_psp_adapter("nowpayments", ui={"psp_merchant_id": KEY}, public_base_url="https://bot.test")
    assert isinstance(adapter, NowPaymentsAdapter)


class NowPaymentsAdapterTests(IsolatedAsyncioTestCase):
    async def test_create_sends_exact_dollar_price_and_fresh_order_id(self) -> None:
        bodies: list[bytes] = []

        def api(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.headers["x-api-key"], KEY)
            self.assertEqual(str(request.url), "https://api.nowpayments.io/v1/invoice")
            bodies.append(request.content)
            sent = json.loads(request.content)
            return httpx.Response(200, json={"id": INVOICE, "order_id": sent["order_id"], "invoice_url": INVOICE_URL})

        async with httpx.AsyncClient(transport=httpx.MockTransport(api)) as client:
            with patch.object(nowpayments, "_http", return_value=client):
                for _ in range(2):
                    result = await NowPaymentsAdapter(api_key=KEY).create_checkout(_request())
        first = json.loads(bodies[0])
        self.assertIn(b'"price_amount": 12.50', bodies[0])
        self.assertEqual(first["price_currency"], "usd")
        self.assertEqual(first["ipn_callback_url"], CALLBACK)
        self.assertEqual(first["success_url"], CALLBACK)
        self.assertTrue(first["order_id"].startswith("pgc-5-"))
        self.assertNotEqual(first["order_id"], json.loads(bodies[1])["order_id"])
        self.assertEqual(result.external_ref, INVOICE)
        self.assertEqual(result.checkout_url, INVOICE_URL)
        self.assertEqual(result.raw["price_usd"], "12.50")

    async def test_invalid_checkout_never_contacts_api(self) -> None:
        with patch.object(nowpayments, "_http") as client:
            for key, req in (
                ("", _request()),
                (KEY, _request(price=None)),
                (KEY, _request(price="0")),
                (KEY, _request(callback="http://bot.test/return")),
            ):
                with self.subTest(key=key, req=req), self.assertRaises(ValueError):
                    await NowPaymentsAdapter(api_key=key).create_checkout(req)
            client.assert_not_called()

    async def test_create_error_is_logged_without_the_key(self) -> None:
        with patch.object(nowpayments, "_http") as client:
            client.return_value.request = AsyncMock(return_value=_resp(400, {"code": "INVALID_REQUEST_PARAMS"}))
            with self.assertLogs(nowpayments.logger, "WARNING") as logs, self.assertRaises(ValueError):
                await NowPaymentsAdapter(api_key=KEY).create_checkout(_request())
        self.assertIn("400", logs.output[0])
        self.assertNotIn(KEY, "".join(logs.output))

    async def _verify(self, payment: httpx.Response | Exception, params: dict | None = None):
        with patch.object(nowpayments, "_http") as client:
            client.return_value.request = AsyncMock(side_effect=[payment])
            result = await NowPaymentsAdapter(api_key=KEY).verify(
                external_ref=INVOICE,
                amount=AMOUNT,
                callback_params={"payment_id": PAYMENT_ID} if params is None else params,
                expected_invoice_id=ORDER_ID,
            )
            calls = [(c.args[0], c.args[1]) for c in client.return_value.request.await_args_list]
        return result, calls

    async def test_finished_payment_of_our_invoice_is_paid(self) -> None:
        result, calls = await self._verify(_resp(200, FINISHED))
        self.assertTrue(result.ok)
        self.assertEqual(result.amount, AMOUNT)
        self.assertEqual(result.reference, PAYMENT_ID)
        self.assertEqual(calls, [("GET", f"https://api.nowpayments.io/v1/payment/{PAYMENT_ID}")])

    async def test_payment_of_another_invoice_is_ignored(self) -> None:
        result, _ = await self._verify(_resp(200, {**FINISHED, "invoice_id": 1}))
        self.assertFalse(result.ok)
        self.assertFalse(result.review_reason)
        self.assertFalse(result.reference)

    async def test_open_payment_keeps_its_id_for_the_poller(self) -> None:
        for status in ("waiting", "confirming", "confirmed", "sending"):
            with self.subTest(status=status):
                result, _ = await self._verify(_resp(200, {**FINISHED, "payment_status": status}))
                self.assertFalse(result.ok)
                self.assertFalse(result.review_reason)
                self.assertEqual(result.reference, PAYMENT_ID)

    async def test_closed_unpaid_payment_stays_open_without_review(self) -> None:
        for status in ("failed", "refunded", "expired"):
            with self.subTest(status=status):
                result, _ = await self._verify(_resp(200, {**FINISHED, "payment_status": status}))
                self.assertFalse(result.ok)
                self.assertFalse(result.review_reason)

    async def test_partial_or_foreign_order_goes_to_review(self) -> None:
        for change, reason in (
            ({"payment_status": "partially_paid"}, "partially_paid"),
            ({"order_id": "pgc-5-other"}, "invoice_mismatch"),
            ({"price_currency": "eur"}, "invoice_mismatch"),
        ):
            with self.subTest(reason=reason, change=change):
                result, _ = await self._verify(_resp(200, {**FINISHED, **change}))
                self.assertFalse(result.ok)
                self.assertEqual(result.review_reason, reason)

    async def test_lookup_failures_stay_retryable(self) -> None:
        for answer in (_resp(404, {}), _resp(500, {}), httpx.ReadTimeout("timeout")):
            with self.subTest(answer=answer):
                result, _ = await self._verify(answer)
                self.assertFalse(result.ok)
                self.assertFalse(result.review_reason)

    async def test_missing_or_malformed_payment_id_never_contacts_api(self) -> None:
        for params in ({}, {"payment_id": "../invoice"}, {"payment_id": "1 OR 1"}):
            with self.subTest(params=params), patch.object(nowpayments, "_http") as client:
                result = await NowPaymentsAdapter(api_key=KEY).verify(
                    external_ref=INVOICE, amount=AMOUNT, callback_params=params, expected_invoice_id=ORDER_ID
                )
                self.assertFalse(result.ok)
                client.assert_not_called()


class NowPaymentsSettlementTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        await add_shop_users(self.Session, 9501, 9502)
        self.payment = dict(FINISHED)
        self.invoice_bodies: list[dict] = []
        client = httpx.AsyncClient(transport=httpx.MockTransport(self._api))
        self.addAsyncCleanup(client.aclose)
        for stub in (
            patch.object(nowpayments, "_http", return_value=client),
            patch("app.services.public_https.https_public_base", return_value="https://bot.test"),
            patch("app.services.payment_settlement.notify_after_settlement", AsyncMock()),
            patch("app.services.payment_settlement.deliver_psp_once", AsyncMock()),
        ):
            stub.start()
            self.addCleanup(stub.stop)
        gateway = {"id": "np", "provider": "nowpayments", "merchant_id": KEY, "webhook_secret": SECRET}
        rates = json.dumps({"USDT": {"mode": "manual", "manual": "100000", "decimals": "2"}})
        async with self.Session() as session:
            await set_settings_bulk(
                session,
                {"psp_gateways": json.dumps([gateway]), "pay_psp_enabled": "1", "crypto_asset_rates": rates},
                reseller_id=9501,
            )
            user = BotUser(telegram_id=7501, username="u", full_name="u", referral_code="np1", role="user")
            session.add(user)
            await session.flush()
            self.uid = user.id
            payment = Payment(
                user_id=user.id,
                amount=AMOUNT,
                method=PaymentMethod.PSP.value,
                status=PaymentStatus.PENDING.value,
                is_wallet_topup=True,
                wallet_shop_id=9501,
            )
            session.add(payment)
            await session.commit()
            row = await create_psp_checkout(session, payment, reseller_id=9501, gateway_id="np")
            self.sid = row.id
        self.assertEqual(row.external_ref, INVOICE)
        self.assertEqual(self.invoice_bodies[0]["price_amount"], 12.5)
        self.payment["order_id"] = self.invoice_bodies[0]["order_id"]

    def _api(self, request: httpx.Request) -> httpx.Response:
        self.assertEqual(request.headers["x-api-key"], KEY)
        if request.method == "POST":
            self.assertEqual(request.url.path, "/v1/invoice")
            body = json.loads(request.content)
            self.assertTrue(body["ipn_callback_url"].startswith("https://bot.test/payments/settlement/psp/nowpayments/"))
            self.invoice_bodies.append(body)
            return httpx.Response(200, json={"id": INVOICE, "order_id": body["order_id"], "invoice_url": INVOICE_URL})
        self.assertEqual(request.url.path, f"/v1/payment/{PAYMENT_ID}")
        return httpx.Response(200, json=self.payment)

    def _args(self, params: dict | None = None) -> dict:
        return dict(
            provider="nowpayments",
            settlement_id=self.sid,
            callback_params={"payment_id": PAYMENT_ID} if params is None else params,
        )

    async def test_repeated_ipn_credits_once_in_own_shop(self) -> None:
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await complete_psp_return(session, reseller_id=9502, **self._args())
            for _ in range(2):
                row = await complete_psp_return(session, reseller_id=9501, **self._args())
                self.assertEqual(row.status, SettlementStatus.SETTLED.value)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9501), AMOUNT)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9502), 0)

    async def test_checkout_without_usdt_rate_is_refused_before_any_row(self) -> None:
        async with self.Session() as session:
            await set_settings_bulk(session, {"crypto_asset_rates": "{}"}, reseller_id=9501)
            clear_settings_cache()
            payment = Payment(
                user_id=self.uid,
                amount=AMOUNT,
                method=PaymentMethod.PSP.value,
                status=PaymentStatus.PENDING.value,
                is_wallet_topup=True,
                wallet_shop_id=9501,
            )
            session.add(payment)
            await session.commit()
            with self.assertRaises(ValueError):
                await create_psp_checkout(session, payment, reseller_id=9501, gateway_id="np")
            self.assertEqual(len(self.invoice_bodies), 1)

    async def test_browser_return_waits_for_the_ipn(self) -> None:
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await complete_psp_return(session, reseller_id=9501, **self._args({"NP_id": PAYMENT_ID}))
            row = await session.get(PaymentSettlement, self.sid)
            self.assertEqual(row.status, SettlementStatus.AWAITING.value)

    async def test_poller_finishes_a_payment_the_ipn_announced_while_open(self) -> None:
        self.payment["payment_status"] = "confirming"
        async with self.Session() as session:
            row = await session.get(PaymentSettlement, self.sid)
            self.assertEqual(_psp_poll_callback_params(row), {})
            with self.assertRaises(ValueError):
                await complete_psp_return(session, reseller_id=9501, **self._args())
            await session.refresh(row)
            self.assertEqual(_psp_poll_callback_params(row), {"payment_id": PAYMENT_ID})
            self.payment["payment_status"] = "finished"
            self.assertEqual(await poll_psp_settlements(session), 1)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9501), AMOUNT)

    async def test_foreign_payment_id_is_not_remembered(self) -> None:
        self.payment["invoice_id"] = 1
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await complete_psp_return(session, reseller_id=9501, **self._args())
            row = await session.get(PaymentSettlement, self.sid)
            self.assertEqual(_psp_poll_callback_params(row), {})

    async def test_partial_payment_is_reviewed_not_credited(self) -> None:
        self.payment["payment_status"] = "partially_paid"
        async with self.Session() as session:
            row = await complete_psp_return(session, reseller_id=9501, **self._args())
            self.assertTrue(is_in_review(row))
            self.assertIn("partially_paid", row.error_message)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9501), 0)

    async def _post_ipn(self, body: bytes, signature: str | None) -> httpx.Response:
        async def get_db() -> AsyncIterator[AsyncSession]:
            async with self.Session() as db:
                yield db

        app = FastAPI()
        register_settlement_pages(app, get_db=get_db)
        headers = {"content-type": "application/json"}
        if signature is not None:
            headers["x-nowpayments-sig"] = signature
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://bot.test") as client:
            return await client.post(
                f"/payments/settlement/psp/nowpayments/return/{self.sid}", content=body, headers=headers
            )

    async def test_signed_ipn_settles(self) -> None:
        payload = {**self.payment, "price_amount": 12.50}
        body = json.dumps(payload).encode()
        response = await self._post_ipn(body, nowpayments.ipn_signature(secret=SECRET, payload=payload))
        self.assertEqual(response.status_code, 200)
        async with self.Session() as session:
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9501), AMOUNT)

    async def test_unsigned_or_forged_ipn_is_refused_before_any_call(self) -> None:
        payload = dict(self.payment)
        body = json.dumps(payload).encode()
        forged = nowpayments.ipn_signature(secret="other", payload=payload)
        for signature in (None, "", "0" * 128, forged):
            with self.subTest(signature=signature):
                response = await self._post_ipn(body, signature)
                self.assertEqual(response.status_code, 401)
        async with self.Session() as session:
            row = await session.get(PaymentSettlement, self.sid)
            self.assertEqual(row.status, SettlementStatus.AWAITING.value)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9501), 0)
