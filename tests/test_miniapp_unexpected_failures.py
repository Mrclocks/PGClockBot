"""An unexpected failure in a Mini App purchase or renewal ends in the route's safe message, not a server crash."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from sqlalchemy.exc import SQLAlchemyError

from app.db.models import BotUser, Plan
from app.services.users import clear_settings_cache, set_setting
from tests.test_miniapp_shop_readonly import CUSTOMER, ShopFixture
from tests.test_miniapp_shop_scope import MAIN_TOKEN, signed

PLAN = 61
PLATFORM_SERVICE = 102
PRICE = 3_000
STARTING_BALANCE = 50_000


class UnexpectedFailureTests(ShopFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            session.add(Plan(id=PLAN, name="platform plan", price=PRICE, duration_days=30, data_limit_gb=10,
                             is_active=True))
            await session.commit()
            await set_setting(session, "pay_wallet_enabled", "1")
        clear_settings_cache()
        self.headers = {"X-Telegram-Init-Data": signed(MAIN_TOKEN, CUSTOMER)}

    async def balance(self) -> int:
        async with self.Session() as session:
            return int((await session.get(BotUser, 10)).wallet_balance)

    async def test_a_purchase_that_crashes_returns_the_safe_message(self) -> None:
        with patch("app.services.orders.create_order", AsyncMock(side_effect=RuntimeError("10.0.0.5 refused"))):
            response = await self.client.post("/api/mini/buy", json={"plan_id": PLAN}, headers=self.headers)
        self.assertEqual((response.status_code, response.json()["detail"]), (500, "خرید ناموفق"))
        self.assertEqual(await self.balance(), STARTING_BALANCE)

    async def test_a_renewal_that_crashes_returns_the_safe_message(self) -> None:
        preview = {"terms": "t", "price": PRICE, "request_key": "renew-key-1"}
        with patch("app.services.service_renewals.preview_terms_match", return_value=True), \
                patch("app.services.orders.renew_service_with_plan",
                      AsyncMock(side_effect=RuntimeError("10.0.0.5 refused"))):
            response = await self.client.post(
                "/api/mini/renew", json={"service_id": PLATFORM_SERVICE, "plan_id": PLAN, "preview": preview},
                headers=self.headers)
        self.assertEqual((response.status_code, response.json()["detail"]), (500, "تمدید ناموفق"))
        self.assertEqual(await self.balance(), STARTING_BALANCE)

    async def test_the_home_screen_still_opens_when_its_summary_fails(self) -> None:
        with patch("app.api.miniapp_pages.customer_home_summary",
                   AsyncMock(side_effect=SQLAlchemyError("summary query failed"))):
            response = await self.client.get("/api/mini/me", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["customer"]["wallet"], STARTING_BALANCE)
