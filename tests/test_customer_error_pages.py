"""Bot customers never see the seller panel's error page, sign-in link or version."""

from __future__ import annotations

import os
import unittest
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request

from app.api.error_pages import ErrorAudience, PAYMENT_TRACKING, error_audience
from app.api.settlement_pages import register_settlement_pages
from app.db import Base
from app.db.models import (
    BotUser,
    Order,
    OrderStatus,
    Payment,
    PaymentMethod,
    PaymentSettlement,
    PaymentStatus,
    ResellerProfile,
    Role,
    SettlementStatus,
)
from app.services.payment_providers import sunpay as sunpay_mod
from app.services.payment_providers.sunpay import close_client
from app.services.payment_settlement import CHANNEL_PSP, idem_key_psp, notify_after_settlement
from app.services.users import clear_settings_cache, set_setting
from app.version import __version__
from tests.postgres_support import scoped_async_engine

os.environ.setdefault("BOT_TOKEN", "1:test")

PANEL_LINKS = ('href="/login"', 'href="/logout"')
PAY_URL = "https://pay.sunpay.test"
TOKEN = "tok-crash"
AMOUNT = 70_000
SHOP_BOT = "folfo_shop_bot"


def _request(path: str, *, cookie: str = "", accept: str = "text/html") -> Request:
    headers = [(b"host", b"bot.test"), (b"accept", accept.encode())]
    if cookie:
        headers.append((b"cookie", cookie.encode()))
    return Request(
        {
            "type": "http",
            "asgi": {"version": "3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 123),
            "server": ("bot.test", 443),
        }
    )


class ErrorAudienceTests(unittest.TestCase):
    def test_payment_and_mini_app_pages_are_for_customers_even_with_a_panel_session(self) -> None:
        for path in (
            "/payments/settlement/psp/sunpay/return/12",
            "/payments/settlement/go/12",
            "/miniapp",
            "/miniapp/s/abc/",
        ):
            with self.subTest(path=path):
                self.assertIs(
                    error_audience(path, has_panel_session=True), ErrorAudience.CUSTOMER
                )

    def test_signed_in_seller_keeps_the_panel_page(self) -> None:
        self.assertIs(error_audience("/finance", has_panel_session=True), ErrorAudience.PANEL)

    def test_anyone_without_a_panel_session_gets_the_customer_page(self) -> None:
        for path in ("/finance", "/no-such-page", "/pg/users"):
            with self.subTest(path=path):
                self.assertIs(
                    error_audience(path, has_panel_session=False), ErrorAudience.CUSTOMER
                )

    def test_signed_out_seller_on_sign_in_pages_keeps_the_panel_page(self) -> None:
        for path in ("/", "/login", "/setup", "/setup/save"):
            with self.subTest(path=path):
                self.assertIs(error_audience(path, has_panel_session=False), ErrorAudience.PANEL)


class GlobalErrorHandlerTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from app.api.app import create_api_app

        cls.app = create_api_app()

    def _handler(self, exc_type: type[BaseException]) -> Any:
        return self.app.exception_handlers[exc_type]

    def _assert_customer_page(self, body: str) -> None:
        for link in PANEL_LINKS:
            self.assertNotIn(link, body)
        self.assertNotIn(f"v{__version__}", body)
        self.assertNotIn("panel-status-brand", body)
        self.assertNotIn("صفحه ورود", body)

    async def test_crash_on_payment_return_shows_tracking_page_without_panel_links(self) -> None:
        request = _request("/payments/settlement/psp/sunpay/return/7", cookie="session=abc")
        resp = await self._handler(Exception)(request, RuntimeError("panel down"))
        body = resp.body.decode()

        self.assertEqual(resp.status_code, 500)
        self._assert_customer_page(body)
        self.assertIn(PAYMENT_TRACKING.title, body)
        self.assertIn("کد پیگیری", body)
        self.assertIn("panel-status-close-btn", body)
        self.assertNotIn("panel down", body)

    async def test_crash_on_mini_app_page_shows_customer_page(self) -> None:
        resp = await self._handler(Exception)(_request("/miniapp/s/abc/"), RuntimeError("x"))
        body = resp.body.decode()

        self.assertEqual(resp.status_code, 500)
        self._assert_customer_page(body)
        self.assertIn("مشکلی پیش آمد", body)

    async def test_not_found_without_panel_session_shows_customer_page(self) -> None:
        resp = await self._handler(StarletteHTTPException)(
            _request("/payments/settlement/go/999"), StarletteHTTPException(status_code=404)
        )
        body = resp.body.decode()

        self.assertEqual(resp.status_code, 404)
        self._assert_customer_page(body)
        self.assertIn("این صفحه پیدا نشد", body)

    async def test_forbidden_and_method_errors_show_customer_page(self) -> None:
        for code in (403, 405):
            with self.subTest(code=code):
                resp = await self._handler(StarletteHTTPException)(
                    _request("/miniapp"), StarletteHTTPException(status_code=code)
                )
                self.assertEqual(resp.status_code, code)
                self._assert_customer_page(resp.body.decode())

    async def test_signed_in_seller_still_gets_panel_error_page(self) -> None:
        request = _request("/finance", cookie="session=abc")
        resp = await self._handler(Exception)(request, RuntimeError("x"))
        body = resp.body.decode()

        self.assertEqual(resp.status_code, 500)
        self.assertIn('href="/login"', body)
        self.assertIn("panel-status-brand", body)

    async def test_json_clients_keep_json_errors(self) -> None:
        request = _request("/payments/settlement/go/1", accept="application/json")
        resp = await self._handler(Exception)(request, RuntimeError("x"))

        self.assertEqual(resp.status_code, 500)
        self.assertEqual(resp.headers["content-type"], "application/json")


class CsrfRejectionTests(unittest.TestCase):
    def test_rejected_cross_site_post_to_payment_return_shows_customer_page(self) -> None:
        from starlette.testclient import TestClient

        from app.api.app import create_api_app

        client = TestClient(create_api_app(), raise_server_exceptions=False)
        client.cookies.set("session", "seller")
        resp = client.post(
            "/payments/settlement/psp/sunpay/return/1",
            headers={"origin": "https://elsewhere.example"},
            data={"success": "1"},
        )

        self.assertEqual(resp.status_code, 403)
        self.assertIn("panel-status-title", resp.text)
        for link in PANEL_LINKS:
            self.assertNotIn(link, resp.text)
        self.assertNotIn("panel-status-brand", resp.text)


class _SunpayReturnFixture:
    """One shop with a bot, a payer and an awaiting SunPay settlement for a wallet top-up."""

    async def asyncSetUp(self) -> None:
        from app.config import get_settings

        get_settings.cache_clear()
        clear_settings_cache()
        await close_client()
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False, class_=AsyncSession)
        async with self.Session() as session:
            owner = BotUser(
                telegram_id=7001, username="shop", full_name="shop",
                referral_code="rs1", role=Role.RESELLER.value,
            )
            session.add(owner)
            await session.flush()
            self.shop_id = int(owner.id)
            session.add(ResellerProfile(user_id=self.shop_id, bot_username=SHOP_BOT))
            for key, value in (
                ("pay_psp_enabled", "1"),
                ("psp_provider", "sunpay"),
                ("psp_merchant_id", "sunpay-test-key-abcdef"),
                ("psp_pay_url", PAY_URL),
            ):
                await set_setting(session, key, value, reseller_id=self.shop_id)
            payer = BotUser(
                telegram_id=7002, username="u", full_name="u", referral_code="rs2",
                role=Role.USER.value, reseller_id=self.shop_id,
            )
            session.add(payer)
            await session.flush()
            payment = Payment(
                user_id=payer.id, amount=AMOUNT, method=PaymentMethod.PSP.value,
                status=PaymentStatus.PENDING.value, is_wallet_topup=True,
                wallet_shop_id=self.shop_id,
            )
            session.add(payment)
            await session.flush()
            self.payment_id = int(payment.id)
            settlement = PaymentSettlement(
                payment_id=self.payment_id, shop_owner_id=self.shop_id, tenant_key=self.shop_id,
                channel=CHANNEL_PSP, provider="sunpay",
                status=SettlementStatus.AWAITING.value, amount=AMOUNT, currency="IRT",
                idempotency_key=idem_key_psp(self.payment_id), external_ref=TOKEN,
                checkout_url=f"{PAY_URL}/pay/{TOKEN}",
            )
            session.add(settlement)
            await session.commit()
            self.sid = int(settlement.id)

        async def get_db():
            async with self.Session() as session:
                yield session

        app = FastAPI()
        register_settlement_pages(app, get_db=get_db)
        self.web = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self) -> None:
        from app.config import get_settings

        await self.web.aclose()
        await close_client()
        await self.engine.dispose()
        clear_settings_cache()
        get_settings.cache_clear()

    def _paid(self, _request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "success": 1,
                "data": {
                    "amount": AMOUNT,
                    "invoice_id": self.sid,
                    "reference": "REF-9",
                    "paid_at": "2026-12-01 10:00:00",
                },
            },
        )


class PspReturnCrashTests(_SunpayReturnFixture, unittest.IsolatedAsyncioTestCase):
    """A delivery crash after the gateway confirmed the money must not end on a 500."""

    async def _return_with_failing_delivery(self) -> httpx.Response:
        gateway = httpx.AsyncClient(transport=httpx.MockTransport(self._paid))
        try:
            with (
                patch.object(sunpay_mod, "_http", return_value=gateway),
                patch.object(sunpay_mod, "_resolve_host_addresses", return_value=["8.8.8.8"]),
                patch("app.services.payment_settlement._public_base", return_value="https://bot.test"),
                patch(
                    "app.services.payment_settlement.approve_payment",
                    AsyncMock(side_effect=RuntimeError("panel connection reset")),
                ),
            ):
                return await self.web.get(
                    f"/payments/settlement/psp/sunpay/return/{self.sid}",
                    params={"success": "1", "token": TOKEN, "invoice_id": str(self.sid)},
                )
        finally:
            await gateway.aclose()

    async def test_delivery_crash_shows_tracking_page_with_shop_bot_link(self) -> None:
        resp = await self._return_with_failing_delivery()

        self.assertEqual(resp.status_code, 202)
        self.assertIn(PAYMENT_TRACKING.title, resp.text)
        self.assertIn("کد پیگیری", resp.text)
        self.assertIn(f'href="tg://resolve?domain={SHOP_BOT}"', resp.text)
        self.assertIn(f'data-https="https://t.me/{SHOP_BOT}"', resp.text)
        for link in PANEL_LINKS:
            self.assertNotIn(link, resp.text)
        self.assertNotIn("panel connection reset", resp.text)

    async def test_delivery_crash_leaves_payment_open_for_the_poller(self) -> None:
        await self._return_with_failing_delivery()

        async with self.Session() as session:
            settlement = await session.get(PaymentSettlement, self.sid)
            payment = await session.get(Payment, self.payment_id)
            assert settlement is not None and payment is not None
            self.assertEqual(settlement.status, SettlementStatus.AWAITING.value)
            self.assertEqual(payment.status, PaymentStatus.PENDING.value)


async def _query_missing_table(session: AsyncSession) -> None:
    """A failing statement: PostgreSQL aborts the transaction until it is rolled back."""
    await session.execute(text("SELECT 1 FROM table_that_does_not_exist"))


class PspReturnNoticeFailureTests(_SunpayReturnFixture, unittest.IsolatedAsyncioTestCase):
    """A failed best-effort notice must not hide a confirmed payment behind an error page."""

    async def _return_paid(self, notify: Any) -> httpx.Response:
        gateway = httpx.AsyncClient(transport=httpx.MockTransport(self._paid))
        try:
            with (
                patch.object(sunpay_mod, "_http", return_value=gateway),
                patch.object(sunpay_mod, "_resolve_host_addresses", return_value=["8.8.8.8"]),
                patch("app.services.payment_settlement._public_base", return_value="https://bot.test"),
                patch("app.services.payment_settlement.notify_after_settlement", notify),
            ):
                return await self.web.get(
                    f"/payments/settlement/psp/sunpay/return/{self.sid}",
                    params={"success": "1", "token": TOKEN, "invoice_id": str(self.sid)},
                )
        finally:
            await gateway.aclose()

    async def _assert_settled(self) -> None:
        async with self.Session() as session:
            settlement = await session.get(PaymentSettlement, self.sid)
            payment = await session.get(Payment, self.payment_id)
            assert settlement is not None and payment is not None
            self.assertEqual(settlement.status, SettlementStatus.SETTLED.value)
            self.assertIsNotNone(settlement.notified_at)
            self.assertEqual(payment.status, PaymentStatus.APPROVED.value)

    async def test_notice_that_fails_on_the_database_still_shows_confirmed_page(self) -> None:
        async def failing_notice(session: AsyncSession, _payment: Payment, _order: Any) -> None:
            await _query_missing_table(session)

        resp = await self._return_paid(failing_notice)

        self.assertEqual(resp.status_code, 200)
        self.assertIn("پرداخت تأیید شد", resp.text)
        self.assertNotIn(PAYMENT_TRACKING.title, resp.text)
        self.assertIn(f"tg://resolve?domain={SHOP_BOT}", resp.text)
        await self._assert_settled()

    async def test_notice_that_swallows_a_database_error_still_shows_confirmed_page(self) -> None:
        async def swallowing_notice(session: AsyncSession, _payment: Payment, _order: Any) -> None:
            try:
                await _query_missing_table(session)
            except Exception:  # noqa: BLE001 - models a best-effort helper that hides its failure
                return

        resp = await self._return_paid(swallowing_notice)

        self.assertEqual(resp.status_code, 200)
        self.assertIn("پرداخت تأیید شد", resp.text)
        self.assertNotIn(PAYMENT_TRACKING.title, resp.text)
        await self._assert_settled()

    async def test_delivery_that_fails_on_the_database_is_still_queued_for_staff(self) -> None:
        recorded: list[tuple[int, str]] = []

        async def record_failure(session: AsyncSession, *, order: Any, payment: Payment, error: str) -> None:
            # Needs a usable session, as the real failed-delivery queue does.
            await session.execute(text("SELECT 1"))
            recorded.append((int(order.id), error))

        async def failing_delivery(_bot: Any, _chat_id: int, session: AsyncSession, *_: Any) -> str:
            await _query_missing_table(session)
            return ""

        async with self.Session() as session:
            payment = await session.get(Payment, self.payment_id)
            assert payment is not None
            order = Order(
                user_id=payment.user_id, reseller_id=self.shop_id, amount=AMOUNT,
                status=OrderStatus.PAID.value,
            )
            session.add(order)
            await session.flush()
            payment.order_id = order.id
            payment.is_wallet_topup = False
            await session.commit()
            bot = MagicMock()
            bot.session.close = AsyncMock()
            with (
                patch("app.services.reseller_bots.open_notify_bot_for_user", AsyncMock(return_value=(bot, False))),
                patch("app.services.delivery.send_delivery_to_user", failing_delivery),
                patch("app.services.delivery_failures.note_delivery_send_failure", record_failure),
            ):
                await notify_after_settlement(session, payment, order)

        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0][0], order.id)


if __name__ == "__main__":
    unittest.main()
