"""A card-auto webhook that the bank sends twice tells the buyer about the payment once."""

from __future__ import annotations

import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.settlement_pages import register_settlement_pages
from app.db.models import Base, BotUser, Order, OrderStatus, Payment, PaymentMethod, PaymentStatus, Role
from app.services import payment_settlement
from app.services.card_auto_webhook import webhook_url
from app.services.payment_providers.card_auto import dumps_canonical, sign_payload
from app.services.users import set_setting
from tests.postgres_support import scoped_async_engine

SECRET = "notice-secret-16ch"
AMOUNT = 15_000


class CardAutoWebhookAddressTests(unittest.TestCase):
    def test_the_settings_page_names_the_addresses_the_server_listens_on(self) -> None:
        app = FastAPI()
        register_settlement_pages(app, get_db=lambda: None)
        listening = {route.path for route in app.routes}
        with patch("app.services.card_auto_webhook.https_public_base", return_value="https://panel.example"):
            self.assertEqual(webhook_url(None), "https://panel.example/payments/settlement/card-auto/platform/webhook")
            self.assertEqual(webhook_url(7), "https://panel.example/payments/settlement/card-auto/shop/7/webhook")
        self.assertLessEqual({"/payments/settlement/card-auto/platform/webhook",
                              "/payments/settlement/card-auto/shop/{reseller_id}/webhook"}, listening)


class CardAutoWebhookNoticeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            await set_setting(session, "pay_card_auto_enabled", "1")
            await set_setting(session, "card_auto_webhook_secret", SECRET)
            user = BotUser(telegram_id=8801, referral_code="CA8801", role=Role.USER.value)
            session.add(user)
            await session.flush()
            order = Order(
                user_id=user.id, amount=AMOUNT, status=OrderStatus.AWAITING_RECEIPT.value,
                payment_method=PaymentMethod.CARD.value,
            )
            session.add(order)
            await session.flush()
            payment = Payment(
                order_id=order.id, user_id=user.id, amount=AMOUNT,
                method=PaymentMethod.CARD.value, status=PaymentStatus.PENDING.value,
            )
            session.add(payment)
            await session.commit()
            await payment_settlement.create_card_auto_awaiting(session, payment)
            self.payment_id = int(payment.id)

        async def get_db():
            async with self.Session() as session:
                yield session

        app = FastAPI()
        register_settlement_pages(app, get_db=get_db)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        await self.engine.dispose()

    async def _post(self, body: bytes) -> httpx.Response:
        return await self.client.post(
            "/payments/settlement/card-auto/platform/webhook",
            content=body,
            headers={"x-signature": sign_payload(SECRET, body), "content-type": "application/json"},
        )

    async def test_a_body_over_the_limit_is_refused_before_all_of_it_is_read(self) -> None:
        sent = 0

        async def endless():
            nonlocal sent
            for _ in range(1_000):
                sent += 1
                yield b"x" * 16_384

        response = await self.client.post("/payments/settlement/card-auto/platform/webhook", content=endless())
        self.assertEqual(response.status_code, 413)
        self.assertLess(sent, 10)

    async def test_a_repeated_webhook_notifies_the_buyer_once(self) -> None:
        async def approve(session, payment, reviewer_tg=0, **_kwargs):
            payment.status = PaymentStatus.APPROVED.value
            await session.commit()

        body = dumps_canonical({
            "amount": AMOUNT, "external_ref": "bank-evt-1", "payment_id": self.payment_id,
            "timestamp": int(time.time()),
        })
        notify = AsyncMock()
        with patch.object(payment_settlement, "approve_payment", approve), \
                patch.object(payment_settlement, "notify_after_settlement", notify):
            first = await self._post(body)
            second = await self._post(body)

        self.assertEqual((first.status_code, second.status_code), (200, 200))
        self.assertEqual((first.json()["status"], second.json()["status"]), ("settled", "settled"))
        notify.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
