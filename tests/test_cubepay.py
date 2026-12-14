"""CubePay card API contract and shop-scoped settlement with a simulated API."""

from __future__ import annotations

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
from app.services.payment_providers import cubepay, get_psp_adapter
from app.services.payment_providers.base import CheckoutRequest
from app.services.payment_providers.cubepay import CubePayAdapter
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

TOKEN = "cube-merchant-token-0123"
AUTHORITY = "bdc9e0497c121d6187750d53798dae81"
ORDER_ID = "pgc-5-0a1b2c3d"
AMOUNT = 20_000
RIALS = AMOUNT * 10
CALLBACK = "https://bot.test/payments/settlement/psp/cubepay/return/5"
LINK = f"https://cubevps.ir/smspay/pay.php?authority={AUTHORITY}"
CREATED = {
    "success": True,
    "authority": AUTHORITY,
    "payment_link": LINK,
    "pay_amount": RIALS + 720,
    "pay_amount_toman": AMOUNT + 72,
    "card": {"number": "6219861900412221", "holder": "Card holder name", "sheba": None},
    "expires_in_minutes": 30,
}
VERIFIED = {"success": True, "message": "Payment verified.", "order_id": ORDER_ID, "amount": RIALS, "status": "verified"}


def _request(amount: object = AMOUNT, currency: str = "IRT", callback: str = CALLBACK) -> CheckoutRequest:
    return CheckoutRequest(5, 9, amount, currency, "order-payment-9", callback, callback, {})  # type: ignore[arg-type]


def _resp(status: int, body: object) -> httpx.Response:
    return httpx.Response(status, json=body, request=httpx.Request("POST", "https://cubevps.ir"))


@pytest.mark.parametrize(
    "change",
    [
        {"success": False},
        {"authority": "../x"},
        {"authority": "short"},
        {"payment_link": f"http://cubevps.ir/smspay/pay.php?authority={AUTHORITY}"},
        {"payment_link": f"https://cubevps.ir.evil.test/smspay/pay.php?authority={AUTHORITY}"},
        {"payment_link": "https://cubevps.ir/smspay/pay.php?authority=someoneelse0"},
        {"payment_link": f"https://cubevps.ir/other.php?authority={AUTHORITY}"},
    ],
)
def test_reject_unusable_invoice(change: dict) -> None:
    with pytest.raises(ValueError):
        cubepay._checkout({**CREATED, **change}, order_id=ORDER_ID)


def test_checkout_keeps_no_card_details() -> None:
    result = cubepay._checkout(CREATED, order_id=ORDER_ID)
    assert result.external_ref == AUTHORITY
    assert result.checkout_url == LINK
    assert result.raw == {"merchant_ref": ORDER_ID}


def test_registry_builds_adapter() -> None:
    adapter = get_psp_adapter("cubepay", ui={"psp_merchant_id": TOKEN}, public_base_url="https://bot.test")
    assert isinstance(adapter, CubePayAdapter)


class CubePayAdapterTests(IsolatedAsyncioTestCase):
    async def test_create_sends_rials_and_a_fresh_order_id(self) -> None:
        bodies: list[dict] = []

        def api(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.headers["Authorization"], f"Bearer {TOKEN}")
            self.assertEqual(str(request.url), "https://cubevps.ir/smspay/api/create-payment.php")
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json=CREATED)

        async with httpx.AsyncClient(transport=httpx.MockTransport(api)) as client:
            with patch.object(cubepay, "_http", return_value=client):
                for _ in range(2):
                    result = await CubePayAdapter(api_token=TOKEN).create_checkout(_request())
        self.assertEqual(result.external_ref, AUTHORITY)
        self.assertEqual(bodies[0]["amount"], RIALS)
        self.assertEqual(bodies[0]["type"], "card")
        self.assertEqual(bodies[0]["callback_url"], CALLBACK)
        self.assertIs(bodies[0]["redirect_after_payment"], True)
        self.assertTrue(bodies[0]["order_id"].startswith("pgc-5-"))
        self.assertNotEqual(bodies[0]["order_id"], bodies[1]["order_id"])
        self.assertEqual(result.raw, {"merchant_ref": bodies[1]["order_id"]})

    async def test_invalid_checkout_never_contacts_api(self) -> None:
        with patch.object(cubepay, "_http") as client:
            for token, req in (
                ("", _request()),
                (TOKEN, _request(currency="IRR")),
                (TOKEN, _request(amount=0)),
                (TOKEN, _request(amount=True)),
                (TOKEN, _request(amount=99)),
                (TOKEN, _request(callback="http://bot.test/return")),
            ):
                with self.subTest(token=token, req=req), self.assertRaises(ValueError):
                    await CubePayAdapter(api_token=token).create_checkout(req)
            client.assert_not_called()

    async def test_create_errors_are_logged_without_the_token(self) -> None:
        for status in (401, 402, 422, 503):
            with self.subTest(status=status), patch.object(cubepay, "_http") as client:
                client.return_value.post = AsyncMock(return_value=_resp(status, {"success": False, "message": "x"}))
                with self.assertLogs(cubepay.logger, "WARNING") as logs, self.assertRaises(ValueError):
                    await CubePayAdapter(api_token=TOKEN).create_checkout(_request())
                self.assertIn(str(status), logs.output[0])
                self.assertNotIn(TOKEN, "".join(logs.output))

    async def _verify(self, answer: httpx.Response | Exception, *, authority: str = AUTHORITY):
        with patch.object(cubepay, "_http") as client:
            client.return_value.post = AsyncMock(side_effect=[answer])
            result = await CubePayAdapter(api_token=TOKEN).verify(
                external_ref=authority,
                amount=AMOUNT,
                callback_params={"status": "paid", "amount": "1", "authority": "other"},
                expected_invoice_id=ORDER_ID,
            )
            calls = [(c.args[0], c.kwargs["json"]) for c in client.return_value.post.await_args_list]
        return result, calls

    async def test_first_verify_is_paid(self) -> None:
        result, calls = await self._verify(_resp(200, VERIFIED))
        self.assertTrue(result.ok)
        self.assertEqual(result.amount, AMOUNT)
        self.assertEqual(calls, [("https://cubevps.ir/smspay/api/verify-payment.php", {"authority": AUTHORITY})])

    async def test_already_verified_counts_as_paid(self) -> None:
        result, _ = await self._verify(_resp(409, {"success": False}))
        self.assertTrue(result.ok)
        self.assertEqual(result.amount, AMOUNT)

    async def test_unpaid_answers_stay_open(self) -> None:
        for answer in (
            _resp(402, {"success": False, "status": "pending"}),
            _resp(410, {"success": False, "status": "expired"}),
            _resp(404, {"success": False}),
            _resp(401, {"success": False}),
            _resp(500, {}),
            _resp(200, {**VERIFIED, "success": False}),
            _resp(200, {**VERIFIED, "status": "pending"}),
            httpx.Response(200, text="<html>", request=httpx.Request("POST", "https://cubevps.ir")),
            httpx.ReadTimeout("timeout"),
        ):
            with self.subTest(answer=answer):
                result, _ = await self._verify(answer)
                self.assertFalse(result.ok)
                self.assertFalse(result.review_reason)

    async def test_paid_mismatch_goes_to_review(self) -> None:
        for change, reason in (
            ({"amount": RIALS + 10}, "amount_mismatch"),
            ({"amount": str(RIALS)}, "amount_mismatch"),
            ({"amount": True}, "amount_mismatch"),
            ({"order_id": "pgc-5-other"}, "invoice_mismatch"),
        ):
            with self.subTest(change=change):
                result, _ = await self._verify(_resp(200, {**VERIFIED, **change}))
                self.assertFalse(result.ok)
                self.assertEqual(result.review_reason, reason)

    async def test_malformed_authority_never_contacts_api(self) -> None:
        with patch.object(cubepay, "_http") as client:
            for authority in ("", "../verify", "a b"):
                result = await CubePayAdapter(api_token=TOKEN).verify(
                    external_ref=authority, amount=AMOUNT, callback_params={}, expected_invoice_id=ORDER_ID
                )
                self.assertFalse(result.ok)
            client.assert_not_called()


class CubePaySettlementTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        await add_shop_users(self.Session, 9601, 9602)
        self.verified = dict(VERIFIED)
        self.verify_posts = 0
        client = httpx.AsyncClient(transport=httpx.MockTransport(self._api))
        self.addAsyncCleanup(client.aclose)
        for stub in (
            patch.object(cubepay, "_http", return_value=client),
            patch("app.services.public_https.https_public_base", return_value="https://bot.test"),
            patch("app.services.payment_settlement.notify_after_settlement", AsyncMock()),
            patch("app.services.payment_settlement.deliver_psp_once", AsyncMock()),
        ):
            stub.start()
            self.addCleanup(stub.stop)
        gateway = {"id": "cube", "provider": "cubepay", "merchant_id": TOKEN}
        async with self.Session() as session:
            await set_settings_bulk(
                session, {"psp_gateways": json.dumps([gateway]), "pay_psp_enabled": "1"}, reseller_id=9601
            )
            user = BotUser(telegram_id=7601, username="u", full_name="u", referral_code="cube1", role="user")
            session.add(user)
            await session.flush()
            self.uid = user.id
            payment = Payment(
                user_id=user.id,
                amount=AMOUNT,
                method=PaymentMethod.PSP.value,
                status=PaymentStatus.PENDING.value,
                is_wallet_topup=True,
                wallet_shop_id=9601,
            )
            session.add(payment)
            await session.commit()
            row = await create_psp_checkout(session, payment, reseller_id=9601, gateway_id="cube")
            self.sid = row.id
            self.assertEqual(row.external_ref, AUTHORITY)
            self.assertNotIn("6219861900412221", row.provider_payload or "")
            self.verified["order_id"] = json.loads(row.provider_payload)["merchant_ref"]

    def _api(self, request: httpx.Request) -> httpx.Response:
        self.assertEqual(request.headers["Authorization"], f"Bearer {TOKEN}")
        body = json.loads(request.content)
        if request.url.path == "/smspay/api/create-payment.php":
            self.assertEqual(body["amount"], RIALS)
            self.assertTrue(body["callback_url"].startswith("https://bot.test/payments/settlement/psp/cubepay/"))
            return httpx.Response(200, json=CREATED)
        self.assertEqual(request.url.path, "/smspay/api/verify-payment.php")
        self.assertEqual(body, {"authority": AUTHORITY})
        self.verify_posts += 1
        if self.verify_posts > 1:
            return httpx.Response(409, json={"success": False, "status": "verified"})
        return httpx.Response(200, json=self.verified)

    def _args(self) -> dict:
        params = {"authority": "someoneelse0", "status": "paid", "amount": "1"}
        return dict(provider="cubepay", settlement_id=self.sid, callback_params=params)

    async def test_repeated_callback_credits_once_in_own_shop(self) -> None:
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await complete_psp_return(session, reseller_id=9602, **self._args())
            for _ in range(2):
                row = await complete_psp_return(session, reseller_id=9601, **self._args())
                self.assertEqual(row.status, SettlementStatus.SETTLED.value)
            self.assertEqual(row.external_ref, AUTHORITY)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9601), AMOUNT)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9602), 0)

    async def test_verify_consumed_before_a_crash_still_settles(self) -> None:
        self.verify_posts = 1  # an earlier verify of ours succeeded, then the process stopped
        async with self.Session() as session:
            row = await complete_psp_return(session, reseller_id=9601, **self._args())
            self.assertEqual(row.status, SettlementStatus.SETTLED.value)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9601), AMOUNT)

    async def test_reviewed_settlement_never_settles_on_a_later_409(self) -> None:
        self.verified["amount"] = RIALS - 10
        async with self.Session() as session:
            row = await complete_psp_return(session, reseller_id=9601, **self._args())
            self.assertTrue(is_in_review(row))
            row = await complete_psp_return(session, reseller_id=9601, **self._args())
            self.assertTrue(is_in_review(row))
            self.assertEqual(self.verify_posts, 1)
            self.assertEqual(await poll_psp_settlements(session), 0)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9601), 0)

    async def test_poller_settles_without_callback(self) -> None:
        async with self.Session() as session:
            row = await session.get(PaymentSettlement, self.sid)
            self.assertEqual(_psp_poll_callback_params(row), {})
            self.assertEqual(await poll_psp_settlements(session), 1)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9601), AMOUNT)

    async def test_callback_post_through_the_route_settles(self) -> None:
        async def get_db() -> AsyncIterator[AsyncSession]:
            async with self.Session() as db:
                yield db

        app = FastAPI()
        register_settlement_pages(app, get_db=get_db)
        body = {"success": True, "status": "paid", "authority": AUTHORITY, "order_id": "x", "amount": 1}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://bot.test") as client:
            response = await client.post(
                f"/payments/settlement/psp/cubepay/return/{self.sid}?authority={AUTHORITY}&status=paid", json=body
            )
        self.assertEqual(response.status_code, 200)
        async with self.Session() as session:
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9601), AMOUNT)
