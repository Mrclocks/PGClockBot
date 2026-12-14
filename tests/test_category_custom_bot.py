"""Bot side of a category's custom plan: where its button sits and who may open it."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers import shop
from app.db.models import Base, BotUser, PlanCategory, PlanCategorySales
from app.services.users import reset_shop_reseller_id, set_shop_reseller_id
from tests.postgres_support import add_rows, scoped_async_engine

SHOP = 2
OTHER_SHOP = 3
UI = {"wholesale_enabled": "1"}


def _callbacks(rows: list[list]) -> list[str]:
    return [button.callback_data for row in rows for button in row]


class CategoryCustomBotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        await add_rows(self.session, [
            BotUser(id=SHOP, telegram_id=102, referral_code="shop", role="reseller"),
            BotUser(id=OTHER_SHOP, telegram_id=103, referral_code="other", role="reseller"),
            PlanCategory(id=10, name="بالا", audience="users", owner_reseller_id=SHOP, is_active=True),
            PlanCategory(id=11, name="پایین", audience="users", owner_reseller_id=SHOP, is_active=True),
            PlanCategory(id=12, name="بی‌اتصال", audience="users", owner_reseller_id=SHOP, is_active=True),
            PlanCategory(id=20, name="دیگری", audience="users", owner_reseller_id=OTHER_SHOP, is_active=True),
            PlanCategorySales(category_id=10, custom_enabled=True, custom_position="top", custom_template_id=7),
            PlanCategorySales(category_id=11, custom_enabled=True, custom_position="bottom", custom_group_ids="4"),
            PlanCategorySales(category_id=12, custom_enabled=True),
            PlanCategorySales(category_id=20, custom_enabled=True, custom_template_id=8),
        ])
        await self.session.commit()
        self.token = set_shop_reseller_id(SHOP)

    async def asyncTearDown(self) -> None:
        reset_shop_reseller_id(self.token)
        await self.session.close()
        await self.engine.dispose()

    async def test_custom_button_follows_the_category_position(self) -> None:
        above, below = await shop._category_sale_rows(self.session, UI, 10, has_plans=True)
        self.assertEqual(_callbacks(above), ["shop:catcustom:10"])
        self.assertEqual(_callbacks(below), ["shop:wholesale:cat:10"])
        above, below = await shop._category_sale_rows(self.session, UI, 11, has_plans=False)
        self.assertEqual(_callbacks(above), [])
        self.assertEqual(_callbacks(below), ["shop:catcustom:11"])

    async def test_no_custom_button_without_a_panel_link_or_in_another_shop(self) -> None:
        for category_id in (12, 20):
            with self.subTest(category_id=category_id):
                above, below = await shop._category_sale_rows(self.session, UI, category_id, has_plans=False)
                self.assertEqual(above + below, [])

    async def test_opening_another_shops_category_custom_plan_is_refused(self) -> None:
        callback = MagicMock()
        callback.data = "shop:catcustom:20"
        callback.answer = AsyncMock()
        state = MagicMock()
        state.update_data = AsyncMock()
        with patch.object(shop, "_answer_shop_maintenance", AsyncMock(return_value=False)), patch.object(
            shop, "get_all_settings", AsyncMock(return_value=dict(UI))
        ), patch.object(shop, "custom_start", AsyncMock()) as start:
            await shop.shop_category_custom(callback, self.session, state)
        callback.answer.assert_awaited_once_with(shop.CUSTOM_UNAVAILABLE, show_alert=True)
        start.assert_not_awaited()
        state.update_data.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
