"""TonPays end to end: settlement flow and the signed webhook route, on PostgreSQL.

The settlement rows carry the ``provider_payload`` that ``create_psp_checkout`` stores, so
the merchant order id is compared exactly as in production.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Callable
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI

from app.api.settlement_pages import register_settlement_pages
from app.db.models import (
    BotUser,
    Payment,
    PaymentMethod,
    PaymentSettlement,
    PaymentStatus,
    SettlementStatus,
)
from app.services.payment_settlement import CHANNEL_PSP, complete_psp_return, idem_key_psp
from app.services.psp_settlement_review import is_in_review
from app.services.users import clear_settings_cache, set_setting
from app.services.wallet import get_wallet_balance
from tests.postgres_support import PostgresTestCase, add_shop_users

AMOUNT = 70_000
SHOP_A = 9201
SHOP_B = 9202
PROVIDER_REF = "tp-777"
ORDER_ID = "1-ab12cd34"
WEBHOOK_BODY = json.dumps(
    {"event": "invoice.completed", "paid": True, "status": "completed", "invoice_id": PROVIDER_REF}
).encode()


def _gateways(secret: str) -> str:
    return json.dumps(
        [{"id": "tp", "name": "TonPays", "provider": "tonpays", "merchant_id": "key", "webhook_secret": secret}]
    )


def _sign(body: bytes, secret: str) -> str:
    ts = int(time.time())
    digest = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={digest}"


def _invoice(**fields: object) -> dict:
    data = {"status": "completed", "paid": True, "request_amount": AMOUNT, "final_amount": AMOUNT + 37, "invoice_id": PROVIDER_REF}
    data.update(fields)
    return {"data": data}


class TonPaysTestBase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        await add_shop_users(self.Session, SHOP_A, SHOP_B)
        async with self.Session() as session:
            await set_setting(session, "psp_gateways", _gateways("platform-secret"))
            for shop, secret in ((SHOP_A, "secret-a"), (SHOP_B, "secret-b")):
                await set_setting(session, "psp_gateways", _gateways(secret), reseller_id=shop)
            user = BotUser(telegram_id=7002, username="u", full_name="u", referral_code="rtp", role="user")
            session.add(user)
            await session.commit()
            self.user_id = int(user.id)
        clear_settings_cache()
        self.gateway_calls = 0
        self.invoice = _invoice(order_id=ORDER_ID)

    async def _settlement(self, *, shop_id: int | None = None, payload: dict | None = None) -> int:
        async with self.Session() as session:
            payment = Payment(
                user_id=self.user_id,
                amount=AMOUNT,
                method=PaymentMethod.PSP.value,
                status=PaymentStatus.PENDING.value,
                is_wallet_topup=True,
            )
            session.add(payment)
            await session.flush()
            settlement = PaymentSettlement(
                payment_id=int(payment.id),
                shop_owner_id=shop_id,
                tenant_key=shop_id or 0,
                channel=CHANNEL_PSP,
                provider="tonpays",
                gateway_id="tp",
                amount=AMOUNT,
                currency="IRT",
                idempotency_key=idem_key_psp(int(payment.id)),
                external_ref=PROVIDER_REF,
                provider_payload=json.dumps(
                    {"merchant_ref": ORDER_ID, "amount": AMOUNT, "status": "pending"} if payload is None else payload
                ),
                status=SettlementStatus.AWAITING.value,
            )
            session.add(settlement)
            await session.commit()
            return int(settlement.id)

    def _gateway(self, _request: httpx.Request) -> httpx.Response:
        self.gateway_calls += 1
        return httpx.Response(200, json=self.invoice, request=_request)

    def _patched(self, approve: AsyncMock) -> Callable[[], object]:
        client = httpx.AsyncClient(transport=httpx.MockTransport(self._gateway))
        self.addAsyncCleanup(client.aclose)
        return lambda: (
            patch("app.services.payment_providers.tonpays._http", return_value=client),
            patch("app.services.payment_settlement.approve_payment", approve),
            patch("app.services.payment_settlement.notify_after_settlement", AsyncMock()),
            patch("app.services.payment_settlement.deliver_psp_once", AsyncMock()),
        )

    async def _row(self, sid: int) -> PaymentSettlement:
        async with self.Session() as session:
            return await session.get(PaymentSettlement, sid)


class TonPaysSettlementFlowTests(TonPaysTestBase):
    async def _complete(self, sid: int, approve: AsyncMock) -> PaymentSettlement:
        p1, p2, p3, p4 = self._patched(approve)()
        with p1, p2, p3, p4:
            async with self.Session() as session:
                try:
                    return await complete_psp_return(
                        session, provider="tonpays", settlement_id=sid, callback_params={"invoice_id": "spoofed"}
                    )
                except ValueError:
                    return await session.get(PaymentSettlement, sid)

    async def test_v2_approved_credits_only_original_toman_once(self) -> None:
        sid = await self._settlement(payload={"merchant_ref": ORDER_ID, "tonpays_version": 2})
        self.invoice = {"success": True, "data": {
            "status": "approved", "amount": AMOUNT * 10, "currency": "IRR",
            "final_amount": AMOUNT * 10 + 50, "paid_amount": AMOUNT * 10 + 50,
            "order_id": ORDER_ID, "invoice_id": PROVIDER_REF,
        }}
        gateway, _, notify, deliver = self._patched(AsyncMock())()
        with gateway, notify, deliver:
            async with self.Session() as session:
                for _ in range(2):
                    row = await complete_psp_return(
                        session, provider="tonpays", settlement_id=sid, callback_params={"invoice_id": "spoofed"}
                    )
                    self.assertEqual(row.status, SettlementStatus.SETTLED.value)
                self.assertEqual(await get_wallet_balance(session, self.user_id), AMOUNT)
                self.assertEqual(self.gateway_calls, 1)

    async def test_paid_invoice_with_our_order_id_settles(self) -> None:
        approve = AsyncMock()
        row = await self._complete(await self._settlement(), approve)
        self.assertEqual(row.status, SettlementStatus.SETTLED.value)
        approve.assert_awaited_once()

    async def test_paid_invoice_with_another_order_id_goes_to_review(self) -> None:
        self.invoice = _invoice(order_id="99-ffff0000")
        approve = AsyncMock()
        row = await self._complete(await self._settlement(), approve)
        self.assertTrue(is_in_review(row))
        self.assertEqual(row.error_message, "review:invoice_mismatch")
        approve.assert_not_awaited()

    async def test_row_without_a_stored_order_id_still_settles(self) -> None:
        approve = AsyncMock()
        row = await self._complete(await self._settlement(payload={"amount": AMOUNT}), approve)
        self.assertEqual(row.status, SettlementStatus.SETTLED.value)

    async def test_unpaid_invoice_stays_open_and_is_never_approved(self) -> None:
        self.invoice = _invoice(status="pending", paid=False, order_id=ORDER_ID)
        approve = AsyncMock()
        sid = await self._settlement()
        await self._complete(sid, approve)
        self.assertEqual((await self._row(sid)).status, SettlementStatus.AWAITING.value)
        approve.assert_not_awaited()

    async def test_repeated_return_does_not_verify_or_settle_again(self) -> None:
        # A second return on a settled row only runs the shared repair path; approve_payment
        # itself is idempotent on the payment status, as for every PSP.
        sid = await self._settlement()
        await self._complete(sid, AsyncMock())
        await self._complete(sid, AsyncMock())
        self.assertEqual((await self._row(sid)).status, SettlementStatus.SETTLED.value)
        self.assertEqual(self.gateway_calls, 1)


class TonPaysWebhookRouteTests(TonPaysTestBase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()

        async def get_db():
            async with self.Session() as session:
                yield session

        app = FastAPI()
        register_settlement_pages(app, get_db=get_db)
        self.web = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.web.aclose)

    async def _post(self, sid: int, signature: str) -> httpx.Response:
        p1, p2, p3, p4 = self._patched(AsyncMock())()
        with p1, p2, p3, p4:
            return await self.web.post(
                f"/payments/settlement/psp/tonpays/return/{sid}",
                content=WEBHOOK_BODY,
                headers={"Content-Type": "application/json", "X-TonPays-Signature": signature},
            )

    async def test_invalid_signature_is_refused_without_touching_the_settlement(self) -> None:
        sid = await self._settlement()
        resp = await self._post(sid, "t=1,v1=deadbeef")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.gateway_calls, 0)
        self.assertEqual((await self._row(sid)).status, SettlementStatus.AWAITING.value)

    async def test_valid_signature_settles_a_paid_invoice(self) -> None:
        sid = await self._settlement()
        resp = await self._post(sid, _sign(WEBHOOK_BODY, "platform-secret"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual((await self._row(sid)).status, SettlementStatus.SETTLED.value)

    async def test_without_a_secret_the_webhook_goes_to_server_side_verify(self) -> None:
        async with self.Session() as session:
            await set_setting(session, "psp_gateways", _gateways(""))
        clear_settings_cache()
        sid = await self._settlement()
        resp = await self._post(sid, "")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.gateway_calls, 1)

    async def test_shop_settlement_only_accepts_its_own_gateway_secret(self) -> None:
        sid = await self._settlement(shop_id=SHOP_A)
        for other in ("secret-b", "platform-secret"):
            with self.subTest(secret=other):
                resp = await self._post(sid, _sign(WEBHOOK_BODY, other))
                self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.gateway_calls, 0)
        self.invoice = _invoice(status="pending", paid=False, order_id=ORDER_ID)
        resp = await self._post(sid, _sign(WEBHOOK_BODY, "secret-a"))
        self.assertNotEqual(resp.status_code, 400)
        self.assertEqual(self.gateway_calls, 1)
        self.assertEqual((await self._row(sid)).status, SettlementStatus.AWAITING.value)
