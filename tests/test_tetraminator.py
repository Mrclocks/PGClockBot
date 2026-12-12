"""Tetraminator contract and shop-scoped settlement with simulated HTTP."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.db.models import BotUser, Payment, PaymentMethod, PaymentStatus, SettlementStatus
from app.services.payment_providers import tetraminator
from app.services.payment_providers.tetraminator import TetraminatorAdapter
from app.services.payment_settlement import _psp_poll_callback_params, complete_psp_return, create_psp_checkout
from app.services.users import clear_settings_cache, set_settings_bulk
from app.services.wallet import get_wallet_balance
from tests.postgres_support import PostgresTestCase, add_shop_users

REF = "abc123"
LINK = f"https://t.me/tetraminator_bot/pay?startapp=choice-{REF}"
PAID = {"status": True, "payment_status": "paid", "pay_id": REF, "amount": 500000}


@pytest.mark.parametrize("change", [{"status": 1}, {"pay_id": "other"}, {"url": "https://example.org"}])
def test_refuse_bad_checkout(change: dict) -> None:
    with pytest.raises(ValueError):
        tetraminator._checkout({"status": True, "pay_id": REF, "url": LINK, **change})


@pytest.mark.parametrize("field, suffix", [("payment_link", "?start=pay_"), ("gateway_link", "/pay?startapp=bank-")])
def test_direct_payment_links(field: str, suffix: str) -> None:
    link = f"https://t.me/tetraminator_bot{suffix}{REF}"
    result = tetraminator._checkout({"status": True, "pay_id": REF, field: link})
    assert result.checkout_url == link


class TetraminatorTests(PostgresTestCase):
    async def test_timeout_is_retryable(self) -> None:
        with patch.object(tetraminator, "_http") as client:
            client.return_value.get = AsyncMock(side_effect=httpx.ReadTimeout("timeout"))
            adapter = TetraminatorAdapter(api_key="test")
            result = await adapter.verify(external_ref=REF, amount=500000, callback_params=PAID)
            self.assertFalse(result.ok)
            self.assertFalse(result.review_reason)

    async def test_check_inquiry(self) -> None:
        adapter = TetraminatorAdapter(api_key="test")
        for code, change, reason in (
            (200, {"status": False}, ""),
            (200, {"payment_status": "pending"}, ""),
            (200, {"amount": 540010}, "amount_mismatch"),
            (200, {"amount": "500000"}, "amount_mismatch"),
            (200, {"pay_id": "other"}, "invoice_mismatch"),
            (403, {}, ""),
            (404, {}, ""),
        ):
            with self.subTest(code=code, change=change), patch.object(tetraminator, "_http") as client:
                client.return_value.get = AsyncMock(return_value=httpx.Response(code, json={**PAID, **change}))
                result = await adapter.verify(external_ref=REF, amount=500000, callback_params=PAID)
                self.assertFalse(result.ok)
                self.assertEqual(result.review_reason, reason)

    def _gateway(self, request: httpx.Request) -> httpx.Response:
        self.assertEqual(request.headers["X-API-KEY"], "shop-key")
        if request.method == "POST":
            self.assertEqual(request.url.path, "/v1/invoice/create")
            body = json.loads(request.content)
            self.assertEqual(body["price"], 500000)
            self.assertIn("https://bot.test/payments/settlement/psp/tetraminator/return/", body["callback_url"])
            return httpx.Response(201, json={"status": True, "pay_id": REF, "url": LINK, "payable": 540010})
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.url.path, f"/v1/payment/inquiry/{REF}")
        return httpx.Response(200, json=PAID)

    async def test_shop_checkout_and_repeated_return(self) -> None:
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        await add_shop_users(self.Session, 9201, 9202)
        gateway = {"id": "tetra", "provider": "tetraminator", "merchant_id": "shop-key", "enabled": True}
        async with self.Session() as session, httpx.AsyncClient(transport=httpx.MockTransport(self._gateway)) as client:
            await set_settings_bulk(
                session,
                {
                    "psp_gateways": json.dumps([gateway]),
                    "pay_psp_enabled": "1",
                },
                reseller_id=9201,
            )
            user = BotUser(telegram_id=7002, username="u", full_name="u", referral_code="ttra", role="user")
            session.add(user)
            await session.flush()
            payment = Payment(
                user_id=user.id,
                amount=500000,
                method=PaymentMethod.PSP.value,
                status=PaymentStatus.PENDING.value,
                is_wallet_topup=True,
                wallet_shop_id=9201,
            )
            session.add(payment)
            await session.commit()
            with (
                patch.object(tetraminator, "_http", return_value=client),
                patch("app.services.public_https.https_public_base", return_value="https://bot.test"),
                patch("app.services.payment_settlement.notify_after_settlement", AsyncMock()),
            ):
                row = await create_psp_checkout(session, payment, reseller_id=9201, gateway_id="tetra")
                self.assertEqual(row.checkout_url, LINK)
                self.assertEqual(_psp_poll_callback_params(row), {})
                args = dict(provider="tetraminator", settlement_id=row.id, callback_params={"pay_id": "other"})
                with self.assertRaises(ValueError):
                    await complete_psp_return(session, reseller_id=9202, **args)
                for _ in range(2):
                    row = await complete_psp_return(session, reseller_id=9201, **args)
                    self.assertEqual(row.status, SettlementStatus.SETTLED.value)
                await session.refresh(payment)
                self.assertEqual(payment.status, PaymentStatus.APPROVED.value)
                self.assertEqual(await get_wallet_balance(session, user, shop_id=9201), 500000)
                self.assertEqual(await get_wallet_balance(session, user, shop_id=9202), 0)
                self.assertEqual(await get_wallet_balance(session, user), 0)
