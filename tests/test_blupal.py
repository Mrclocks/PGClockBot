"""BluPal invoices, live-only settlement, and untrusted webhook delivery."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.settlement_pages import register_settlement_pages
from app.db.models import BotUser, Payment, PaymentMethod, PaymentSettlement, PaymentStatus, SettlementStatus
from app.services import blupal_webhook
from app.services.payment_providers import blupal
from app.services.payment_providers.base import CheckoutRequest
from app.services.payment_settlement import complete_psp_return, create_psp_checkout, poll_psp_settlements
from app.services.psp_settlement_review import is_in_review
from app.services.users import clear_settings_cache, set_settings_bulk
from app.services.wallet import get_wallet_balance
from tests.postgres_support import PostgresTestCase, add_shop_users

LINK = "https://blupal.top/payment/Token123"
KEY = "blu_live_example"
INVOICE = {"success": True, "invoice_id": 123, "mode": "live", "amount": 1000000, "final_amount": 1000123}
CREATED = {**INVOICE, "status": "PENDING", "payment_link": LINK}
PAID = {**INVOICE, "status": "PAID", "transaction_id": 456}
EVENT = {**PAID, "event": "payment.completed"}


def _checkout(amount: int, currency: str = "IRT") -> CheckoutRequest:
    return CheckoutRequest(1, 2, amount, currency, "invoice", "", "", {})


@pytest.mark.parametrize(
    "change",
    [
        {"success": 1},
        {"invoice_id": True},
        {"amount": 1000123},
        {"mode": "sandbox"},
        {"payment_link": "https://blupal.top.example/payment/token"},
        {"status": "PAID"},
    ],
)
def test_reject_invalid_checkout(change: dict) -> None:
    with pytest.raises(ValueError):
        blupal._checkout({**CREATED, **change}, 1000000)


class BluPalAdapterTests(IsolatedAsyncioTestCase):
    async def test_limits_currency_and_test_keys(self) -> None:
        with patch.object(blupal, "_http") as client:
            for req in (_checkout(9999), _checkout(50000001), _checkout(100000, "IRR")):
                with self.assertRaises(ValueError):
                    await blupal.BluPalAdapter(api_key=KEY).create_checkout(req)
            with self.assertRaises(ValueError):
                await blupal.BluPalAdapter(api_key="blu_test_example").create_checkout(_checkout(100000))
            client.assert_not_called()

    async def test_boundaries_and_private_fields(self) -> None:
        for amount in (10000, 50000000):

            def create(request: httpx.Request) -> httpx.Response:
                rials = json.loads(request.content)["amount"]
                self.assertEqual(rials, amount * 10)
                return httpx.Response(201, json={**CREATED, "amount": rials, "card_number": "private"})

            async with httpx.AsyncClient(transport=httpx.MockTransport(create)) as client:
                with patch.object(blupal, "_http", return_value=client):
                    result = await blupal.BluPalAdapter(api_key=KEY).create_checkout(_checkout(amount))
                    self.assertEqual(result.external_ref, "123")
                    self.assertIsNone(result.raw)

    async def test_verify(self) -> None:
        adapter = blupal.BluPalAdapter(api_key=KEY)
        for code, change in (
            (200, {"mode": "sandbox"}),
            (200, {"success": 1}),
            (200, {"status": "PENDING"}),
            (200, {"status": "EXPIRED"}),
            (200, {"status": "CANCELED"}),
            (200, {"amount": "1000000"}),
            (401, {}),
            (403, {}),
            (404, {}),
        ):
            with self.subTest(code=code, change=change), patch.object(blupal, "_http") as client:
                response = httpx.Response(
                    code, json={**PAID, **change}, request=httpx.Request("GET", "https://blupal.top")
                )
                client.return_value.get = AsyncMock(return_value=response)
                result = await adapter.verify(external_ref="123", amount=100000, callback_params=EVENT)
                self.assertFalse(result.ok)

    async def test_tracking_reference_preserves_string_and_integer(self) -> None:
        adapter = blupal.BluPalAdapter(api_key=KEY)
        for value in (456, "00456", "blu-23"):
            with self.subTest(value=value), patch.object(blupal, "_http") as client:
                response = httpx.Response(
                    200, json={**PAID, "transaction_id": value}, request=httpx.Request("GET", "https://blupal.top")
                )
                client.return_value.get = AsyncMock(return_value=response)
                result = await adapter.verify(external_ref="123", amount=100000, callback_params={})
                self.assertTrue(result.ok)
                self.assertEqual(result.reference, str(value))

    async def test_timeout(self) -> None:
        adapter = blupal.BluPalAdapter(api_key=KEY)
        with patch.object(blupal, "_http") as client:
            client.return_value.post = AsyncMock(side_effect=httpx.ReadTimeout("timeout"))
            client.return_value.get = AsyncMock(side_effect=httpx.ReadTimeout("timeout"))
            with self.assertRaises(ValueError):
                await adapter.create_checkout(_checkout(100000))
            result = await adapter.verify(external_ref="123", amount=100000, callback_params=EVENT)
            self.assertFalse(result.ok)
            self.assertFalse(result.review_reason)


class BluPalSettlementTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        await add_shop_users(self.Session, 9201, 9202)
        gateway = {"id": "blue", "provider": "blupal", "merchant_id": KEY, "enabled": True}
        self.inquiry = PAID
        client = httpx.AsyncClient(transport=httpx.MockTransport(self._gateway))
        self.addAsyncCleanup(client.aclose)
        for stub in (
            patch.object(blupal, "_http", return_value=client),
            patch("app.services.payment_settlement.notify_after_settlement", AsyncMock()),
            patch("app.services.payment_settlement.deliver_psp_once", AsyncMock()),
        ):
            stub.start()
            self.addCleanup(stub.stop)
        async with self.Session() as session:
            await set_settings_bulk(
                session, {"psp_gateways": json.dumps([gateway]), "pay_psp_enabled": "1"}, reseller_id=9201
            )
            user = BotUser(telegram_id=7002, username="u", full_name="u", referral_code="blu", role="user")
            session.add(user)
            await session.flush()
            self.uid = user.id
            payment = Payment(
                user_id=user.id,
                amount=100000,
                method=PaymentMethod.PSP.value,
                status=PaymentStatus.PENDING.value,
                is_wallet_topup=True,
                wallet_shop_id=9201,
            )
            session.add(payment)
            await session.commit()
            row = await create_psp_checkout(session, payment, reseller_id=9201, gateway_id="blue")
            self.assertEqual(row.checkout_url, LINK)
            self.sid = row.id
            self.args = dict(provider="blupal", settlement_id=row.id, callback_params={"invoice_id": "999"})

    def _gateway(self, request: httpx.Request) -> httpx.Response:
        self.assertEqual(request.headers["X-API-Key"], KEY)
        if request.method == "POST":
            self.assertEqual(str(request.url), "https://blupal.top/api/v1/invoices/create")
            self.assertEqual(json.loads(request.content), {"amount": 1000000})
            return httpx.Response(200, json=CREATED)
        self.assertEqual(str(request.url), "https://blupal.top/api/v1/invoices/123")
        return httpx.Response(200, json=self.inquiry)

    async def test_approve_once(self) -> None:
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await complete_psp_return(session, reseller_id=9202, **self.args)
            for _ in range(2):
                row = await complete_psp_return(session, reseller_id=9201, **self.args)
                self.assertEqual(row.status, SettlementStatus.SETTLED.value)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9201), 100000)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9202), 0)
            self.assertEqual(await get_wallet_balance(session, self.uid), 0)

    async def _review(self, change: dict) -> None:
        self.inquiry = {**PAID, **change}
        async with self.Session() as session:
            row = await complete_psp_return(session, reseller_id=9201, **self.args)
            self.assertTrue(is_in_review(row))
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9201), 0)

    async def test_wrong_reference(self) -> None:
        await self._review({"invoice_id": 999})

    async def test_one_rial_difference(self) -> None:
        await self._review({"amount": 1000001})

    async def test_webhook_only_schedules_scoped_inquiry(self) -> None:
        async def get_db() -> AsyncIterator[AsyncSession]:
            async with self.Session() as db:
                yield db

        app = FastAPI()
        register_settlement_pages(app, get_db=get_db)
        cfg = patch.object(blupal_webhook, "get_settings")
        cfg.start().return_value.web_secret = "a-long-web-secret-for-local-testing"
        self.addCleanup(cfg.stop)
        with patch.object(blupal_webhook, "https_public_base", return_value="https://bot.test"):
            path = blupal_webhook.webhook_url(9201)
            other = blupal_webhook.webhook_url(9202)
            self.assertNotEqual(path.split("/")[-1], other.split("/")[-1])
        async with (
            self.Session() as session,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://bot.test") as http,
        ):
            row = await session.get(PaymentSettlement, self.sid)
            row.next_check_at = datetime.now(timezone.utc) + timedelta(hours=1)
            await session.commit()
            self.assertEqual((await http.post(path, json={**EVENT, "mode": "sandbox"})).status_code, 400)
            swapped = path.replace("/9201/", "/9202/")
            self.assertEqual((await http.post(swapped, json=EVENT)).status_code, 404)
            self.assertEqual((await http.post(other, json=EVENT)).status_code, 200)
            self.assertEqual((await http.post(path.rsplit("/", 1)[0], json=EVENT)).status_code, 404)
            self.assertEqual(await poll_psp_settlements(session), 0)
            for _ in range(2):
                response = await http.post(path, json=EVENT)
                self.assertEqual(response.json(), {"received": True})
            await session.refresh(row)
            self.assertEqual(row.status, SettlementStatus.AWAITING.value)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9201), 0)
            self.assertEqual(await poll_psp_settlements(session), 1)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9201), 100000)
