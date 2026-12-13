"""AtlasPay customer instructions and server-side settlement."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.bot.handlers.psp_check import checkout_message
from app.db.models import BotUser, Payment, PaymentMethod, PaymentStatus, SettlementStatus
from app.services.payment_providers import atlaspay
from app.services.payment_providers.base import CheckoutRequest
from app.services.payment_settlement import complete_psp_return, create_psp_checkout_with_details, poll_psp_settlements
from app.services.psp_settlement_review import is_in_review
from app.services.users import clear_settings_cache, set_settings_bulk
from app.services.wallet import get_wallet_balance
from app.services.wallet_topup import _prepare_payment
from tests.postgres_support import PostgresTestCase, add_shop_users

BASE = "https://api.atlaspay.space/api/v1/orders"
KEY = "test-key"
LINK = "https://t.me/atlaspaybot/pay?startapp=order_58_secret"
RECEIPT = "https://t.me/atlaspaybot?start=r_58_secure"
CARD = "1234567812345678"
CREATED = {
    "orderId": 58,
    "totalAmountToman": 109739,
    "trackingCode": "abc123",
    "paymentDeadlineAt": (datetime.now(timezone.utc) + timedelta(minutes=20)).isoformat(),
    "customerStartLink": LINK,
    "receiptBotLink": RECEIPT,
    "cardNumberMasked": "1234****5678",
}
DIRECT = {**CREATED, "cardNumber": CARD, "cardHolderName": "Ali <Foo>", "bankName": "Bank"}
PAID = {
    "success": True,
    "id": 58,
    "status": "settled",
    "paid": True,
    "totalAmountToman": 109739,
    "requiresManualDelivery": False,
}


def _message(data: dict, chat: int = 7002) -> tuple:
    result = atlaspay._checkout(data, "merchant", 100000)
    row = SimpleNamespace(
        provider="atlaspay",
        id=11,
        external_ref=result.external_ref,
        checkout_url=result.checkout_url,
        provider_payload=json.dumps(result.raw),
    )
    callback = SimpleNamespace(
        message=SimpleNamespace(chat=SimpleNamespace(type="private", id=chat)), from_user=SimpleNamespace(id=7002)
    )
    return checkout_message(callback, SimpleNamespace(telegram_id=7002), row, {}, "100,000", result.card)


def test_direct_card_and_receipt_in_one_private_message() -> None:
    text, rows = _message({**DIRECT, "paymentDeadlineAt": "2099-01-01T10:15:00Z"})
    assert "۱۳:۴۵" in text and "۲۰ دقیقه" not in text
    assert all(v in text for v in (f"<code>{CARD}</code>", "۱۰۹٬۷۳۹", "Ali &lt;Foo&gt;", "Bank", "abc123", "۲ دقیقه", "یک رسید"))
    assert "100,000" not in text
    assert rows[0][0].url == LINK
    assert rows[1][0].url == RECEIPT
    assert rows[2][0].callback_data == "pspchk:11"
    text, rows = _message(DIRECT, 9001)
    assert CARD not in text and not rows


def test_masked_card_still_has_receipt_and_legacy_link_is_optional() -> None:
    text, rows = _message(CREATED)
    assert "****" not in text and rows[1][0].url == RECEIPT
    text, rows = _message({**CREATED, "receiptBotLink": None})
    assert "ارسال رسید" not in text
    assert [r[0].url for r in rows if r[0].url] == [LINK]


@pytest.mark.parametrize(
    "change",
    [
        {"customerStartLink": LINK.replace("58", "59")},
        {"receiptBotLink": RECEIPT.replace("atlaspaybot", "elsewhere")},
        {"totalAmountToman": 99999},
        {"orderId": True},
        {"totalAmountToman": "109739"},
        {"paymentDeadlineAt": "bad"},
    ],
)
def test_invalid_checkout(change: dict) -> None:
    with pytest.raises(ValueError):
        atlaspay._checkout({**CREATED, **change}, "merchant", 100000)


class AtlasAdapterTests(IsolatedAsyncioTestCase):
    async def test_reference_survives_timeout(self) -> None:
        adapter = atlaspay.AtlasPayAdapter(api_key=KEY)
        req = CheckoutRequest(1, 2, 100000, "IRT", "test", "", "", {"telegram_id": 7})
        refs = []

        def respond(request: httpx.Request) -> httpx.Response:
            refs.append(json.loads(request.content)["merchantOrderRef"])
            if len(refs) == 1:
                raise httpx.ReadTimeout("timeout")
            return httpx.Response(400)

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            with patch.object(atlaspay, "_http", return_value=client):
                for _ in range(2):
                    with self.assertRaises(ValueError):
                        await adapter.create_checkout(req)
        self.assertEqual(refs[0], refs[1])

    async def test_missing_buyer_and_bad_amount(self) -> None:
        with patch.object(atlaspay, "_http") as client:
            for amount, buyer in [(49999, 7), (2000001, 7), (100000, None)]:
                with self.assertRaises(ValueError):
                    await atlaspay.AtlasPayAdapter(api_key=KEY).create_checkout(
                        CheckoutRequest(1, 2, amount, "IRT", "test", "", "", {"telegram_id": buyer})
                    )
            client.assert_not_called()

    async def test_short_verify_fetches_merchant_reference(self) -> None:
        result = atlaspay._checkout(CREATED, "merchant", 100000)
        adapter = atlaspay.AtlasPayAdapter(api_key=KEY, payload=json.dumps(result.raw))
        order = {**PAID, "merchantOrderRef": "merchant"}
        del order["paid"]

        def respond(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                self.assertEqual(str(request.url), BASE + "/58")
                return httpx.Response(200, json=order)
            return httpx.Response(200, json=PAID)

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            with patch.object(atlaspay, "_http", return_value=client):
                verified = await adapter.verify(external_ref="58", amount=100000, callback_params={})
                self.assertTrue(verified.ok)
                order["requiresManualDelivery"] = True
                verified = await adapter.verify(external_ref="58", amount=100000, callback_params={})
                self.assertEqual(verified.review_reason, "atlas_manual")

    async def test_transport_failure(self) -> None:
        with patch.object(atlaspay, "_http") as client:
            client.return_value.post = AsyncMock(side_effect=httpx.ReadTimeout("timeout"))
            result = await atlaspay.AtlasPayAdapter(api_key=KEY).verify(
                external_ref="58", amount=100000, callback_params=PAID
            )
            self.assertFalse(result.ok)
            self.assertFalse(result.review_reason)


class AtlasPaySettlementTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        await add_shop_users(self.Session, 9201, 9202)
        gateway = {"id": "atlas", "provider": "atlaspay", "merchant_id": KEY, "enabled": True}
        self.inquiry = PAID.copy()
        client = httpx.AsyncClient(transport=httpx.MockTransport(self._gateway))
        self.addAsyncCleanup(client.aclose)
        for stub in (
            patch.object(atlaspay, "_http", return_value=client),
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
            row, card = await create_psp_checkout_with_details(session, payment, reseller_id=9201, gateway_id="atlas")
            self.assertEqual(row.checkout_url, LINK)
            self.assertNotIn(CARD, row.provider_payload)
            self.assertNotIn("Ali", row.provider_payload)
            self.assertEqual(card.number, CARD)
            self.sid = row.id
            self.args = dict(provider="atlaspay", settlement_id=row.id, callback_params={"invoice_id": "999"})

    def _gateway(self, request: httpx.Request) -> httpx.Response:
        self.assertEqual(request.headers["X-API-Key"], KEY)
        self.assertEqual(request.method, "POST")
        if str(request.url) == BASE:
            body = json.loads(request.content)
            self.assertEqual(body["baseAmountToman"], 100000)
            self.assertEqual(body["customerTelegramId"], 7002)
            self.inquiry["merchantOrderRef"] = body["merchantOrderRef"]
            return httpx.Response(201, json=DIRECT)
        self.assertEqual(str(request.url), BASE + "/58/verify")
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
        self.inquiry.update(change)
        async with self.Session() as session:
            row = await complete_psp_return(session, reseller_id=9201, **self.args)
            self.assertTrue(is_in_review(row))
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9201), 0)

    async def test_manual_underpayment(self) -> None:
        await self._review({"requiresManualDelivery": True, "actualReceivedAmountToman": 75000})

    async def test_missing_delivery_flag(self) -> None:
        self.inquiry.pop("requiresManualDelivery")
        await self._review({})

    async def test_string_amount(self) -> None:
        await self._review({"totalAmountToman": "109739"})

    async def test_wrong_reference(self) -> None:
        await self._review({"merchantOrderRef": "other"})

    async def test_wrong_provider_id(self) -> None:
        await self._review({"id": 59})

    async def test_pending_or_disputed_never_settle(self) -> None:
        async with self.Session() as session:
            for status in (
                "disputed",
                "underpaid_review",
                "admin_review",
                "rejected",
                "cancelled",
                "underpaid_awaiting_remainder",
            ):
                self.inquiry.update(status=status)
                with self.assertRaises(ValueError):
                    await complete_psp_return(session, reseller_id=9201, **self.args)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9201), 0)

    async def test_wrong_total(self) -> None:
        await self._review({"totalAmountToman": 100000})

    async def test_late_payment(self) -> None:
        async with self.Session() as session:
            self.inquiry.update(status="expired", paid=False)
            self.assertEqual(await poll_psp_settlements(session), 0)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9201), 0)
            self.inquiry.update(status="confirmed", paid=True)
            await complete_psp_return(session, reseller_id=9201, **self.args)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9201), 100000)

    async def test_topup_shows_direct_card(self) -> None:
        async with self.Session() as session:
            payment = Payment(
                user_id=self.uid,
                amount=100000,
                method=PaymentMethod.PSP.value,
                status=PaymentStatus.PENDING.value,
                is_wallet_topup=True,
                wallet_shop_id=9201,
            )
            session.add(payment)
            await session.commit()
            start = await _prepare_payment(session, payment, "psp", {"id": "atlas"}, {})
            self.assertEqual(start.atlas_total, 109739)
            self.assertEqual(start.atlas_card, CARD)
            self.assertNotIn(CARD, start.note)
            self.assertEqual(start.atlas_receipt_url, RECEIPT)
            self.assertFalse(start.needs_receipt)
