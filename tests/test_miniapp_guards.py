"""The Mini App refuses what it must: a switched-off app, oversized initData, another person's order or shop,
and it never shows a customer internal error text."""

from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import urlencode
from unittest.mock import AsyncMock, patch

from app.api.miniapp_pages import _reseller_ops_payload
from app.db.models import BotUser, Order, Plan, ResellerProfile
from app.services.orders import pay_with_wallet
from app.services.users import clear_settings_cache, set_setting
from tests.test_miniapp_shop_readonly import CUSTOMER, SHOP, ShopFixture
from tests.test_miniapp_onboarding import signed as signed_with_fields
from tests.test_miniapp_shop_scope import MAIN_TOKEN, signed

PLATFORM_PLAN = 61
CUSTOMER_ID = 10
BUY_FAILED = "خرید ناموفق"


class PlatformMiniCase(ShopFixture):
    def headers(self, init_data: str | None = None) -> dict[str, str]:
        return {"X-Telegram-Init-Data": init_data if init_data is not None else signed(MAIN_TOKEN, CUSTOMER)}

    async def balance(self) -> int:
        async with self.Session() as session:
            return int((await session.get(BotUser, CUSTOMER_ID)).wallet_balance)


class AccessGateTests(PlatformMiniCase):
    async def test_a_signed_request_is_served(self) -> None:
        response = await self.client.get("/api/mini/me", headers=self.headers())
        self.assertEqual(response.status_code, 200)

    async def test_nothing_is_served_while_the_mini_app_is_switched_off(self) -> None:
        off = SimpleNamespace(miniapp_enabled=False, bot_token=MAIN_TOKEN, currency="تومان", miniapp_url="")
        with patch("app.services.miniapp_auth.get_settings", return_value=off):
            response = await self.client.get("/api/mini/me", headers=self.headers())
        self.assertEqual(response.status_code, 404)

    async def test_init_data_in_the_address_is_ignored(self) -> None:
        query = urlencode({"initData": signed(MAIN_TOKEN, CUSTOMER)})
        response = await self.client.get(f"/api/mini/me?{query}")
        self.assertEqual(response.status_code, 401)

    async def test_oversized_init_data_is_refused_even_when_signed(self) -> None:
        oversized = signed_with_fields(MAIN_TOKEN, CUSTOMER, first_name="x" * 9000)
        response = await self.client.get("/api/mini/me", headers=self.headers(oversized))
        self.assertEqual(response.status_code, 401)


class BuyErrorTextTests(PlatformMiniCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            session.add(Plan(id=PLATFORM_PLAN, name="platform plan", price=3_000, duration_days=30,
                             data_limit_gb=10, is_active=True))
            await session.commit()
            await set_setting(session, "pay_wallet_enabled", "1")
        clear_settings_cache()

    async def buy_failing_with(self, error: Exception):
        with patch("app.services.orders.create_order", AsyncMock(side_effect=error)):
            return await self.client.post("/api/mini/buy", json={"plan_id": PLATFORM_PLAN}, headers=self.headers())

    async def test_an_internal_message_is_replaced_by_a_safe_one(self) -> None:
        response = await self.buy_failing_with(ValueError("service has no panel user"))
        self.assertEqual((response.status_code, response.json()["detail"]), (400, BUY_FAILED))

    async def test_a_customer_message_is_shown_as_is(self) -> None:
        response = await self.buy_failing_with(ValueError("موجودی کیف پول کافی نیست"))
        self.assertEqual(response.json()["detail"], "موجودی کیف پول کافی نیست")


class ForeignRecordTests(PlatformMiniCase):
    async def test_a_wallet_payment_for_another_persons_order_is_refused(self) -> None:
        async with self.Session() as session:
            session.add(Order(id=900, user_id=SHOP, amount=1_000, status="pending"))
            await session.commit()
            order = await session.get(Order, 900)
            customer = await session.get(BotUser, CUSTOMER_ID)
            with self.assertRaises(ValueError):
                await pay_with_wallet(session, order, customer)
        self.assertEqual(await self.balance(), 50_000)
        async with self.Session() as session:
            self.assertEqual((await session.get(Order, 900)).status, "pending")

    async def test_another_shops_profile_yields_no_ops_figures(self) -> None:
        async with self.Session() as session:
            foreign = await session.get(ResellerProfile, 1)
            customer = await session.get(BotUser, CUSTOMER_ID)
            with patch("app.api.home_pages._reseller_shop_stats", AsyncMock(return_value={"users": 99})) as stats:
                payload = await _reseller_ops_payload(session, foreign, user=customer)
        stats.assert_not_awaited()
        self.assertEqual(payload["stats"]["users"], 0)
        self.assertEqual(payload["shop"]["bot_username"], "")
