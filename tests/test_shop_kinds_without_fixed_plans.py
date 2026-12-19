"""A shop sells trial and custom plans whether or not it also sells fixed plans.

Customers of the platform bot and of a shop bot used to see the custom plan only
once a fixed plan existed. The owner's bot also read the first trial plan of any
shop, so a shop's own trial could stand in for the platform's.
"""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers.admin_plans import _build_trial_screen, users_fixed_list_view, users_plans_overview_view
from app.bot.handlers.shop import _shop_kind_flags
from app.db.models import BotUser, Order, Plan, ResellerSetting
from app.services.orders import create_custom_order
from app.services.quick_switches import TRIAL_KEY, _apply_switch
from app.services.users import clear_settings_cache, reset_shop_reseller_id, set_settings_bulk, set_shop_reseller_id
from tests.postgres_support import add_rows, scoped_async_engine

SHOP = 2
CUSTOM_ON = {
    "custom_plan_enabled": "1",
    "custom_plan_price_per_gb": "100",
    "custom_plan_price_per_day": "100",
    "custom_plan_group_ids": "3",
}


class ShopCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        clear_settings_cache()
        self.engine = scoped_async_engine()
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        await add_rows(self.session, [
            BotUser(id=SHOP, telegram_id=102, referral_code="shop", role="reseller"),
            BotUser(id=1, telegram_id=101, referral_code="buyer"),
        ])
        await self.session.commit()

    async def asyncTearDown(self) -> None:
        clear_settings_cache()
        await self.session.close()
        await self.engine.dispose()

    async def kinds(self) -> dict[str, bool]:
        clear_settings_cache()
        user = await self.session.get(BotUser, 1)
        _ui, fixed_on, trial_on, custom_on, wholesale_on, *_rest = await _shop_kind_flags(self.session, user)
        return {"fixed": fixed_on, "trial": trial_on, "custom": custom_on, "wholesale": wholesale_on}


class PlatformShopKindTests(ShopCase):
    async def test_a_custom_plan_alone_is_on_sale(self) -> None:
        await set_settings_bulk(self.session, CUSTOM_ON)
        self.assertEqual(await self.kinds(), {"fixed": False, "trial": False, "custom": True, "wholesale": False})

    async def test_a_trial_plan_alone_is_on_sale(self) -> None:
        self.session.add(Plan(name="trial", price=0, is_active=True, is_trial=True))
        await self.session.commit()
        await set_settings_bulk(self.session, {"trial_enabled": "1"})
        kinds = await self.kinds()
        self.assertTrue(kinds["trial"])
        self.assertFalse(kinds["fixed"])

    async def test_a_custom_order_needs_no_fixed_plan(self) -> None:
        await set_settings_bulk(self.session, CUSTOM_ON)
        clear_settings_cache()
        with patch("app.services.orders.require_purchase_contact", AsyncMock()):
            order = await create_custom_order(self.session, user_id=1, data_limit_gb=10, duration_days=30)
        self.assertEqual(order.note, "custom")

    async def test_a_switched_off_custom_plan_stays_hidden_and_unsellable(self) -> None:
        await set_settings_bulk(self.session, {**CUSTOM_ON, "custom_plan_enabled": "0"})
        self.assertFalse((await self.kinds())["custom"])
        clear_settings_cache()
        with patch("app.services.orders.require_purchase_contact", AsyncMock()), self.assertRaises(ValueError):
            await create_custom_order(self.session, user_id=1, data_limit_gb=10, duration_days=30)
        self.assertIsNone(await self.session.scalar(select(Order.id)))


class ShopBotKindTests(ShopCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.token = set_shop_reseller_id(SHOP)

    async def asyncTearDown(self) -> None:
        reset_shop_reseller_id(self.token)
        await super().asyncTearDown()

    async def test_a_shop_sells_its_custom_plan_without_fixed_plans(self) -> None:
        await set_settings_bulk(self.session, {"custom_plan_enabled": "1"}, reseller_id=SHOP)
        self.session.add(ResellerSetting(reseller_user_id=SHOP, key="custom_plan_group_ids", value="4"))
        await self.session.commit()
        self.assertTrue((await self.kinds())["custom"])

    async def test_a_shop_never_borrows_the_platform_custom_link(self) -> None:
        platform = set_shop_reseller_id(None)
        try:
            await set_settings_bulk(self.session, CUSTOM_ON)
        finally:
            reset_shop_reseller_id(platform)
        await set_settings_bulk(self.session, {"custom_plan_enabled": "1"}, reseller_id=SHOP)
        self.assertFalse((await self.kinds())["custom"])

    async def test_a_shop_sells_its_own_trial_without_fixed_plans(self) -> None:
        self.session.add(Plan(name="shop trial", price=0, is_active=True, is_trial=True, owner_reseller_id=SHOP))
        await self.session.commit()
        await set_settings_bulk(self.session, {"trial_enabled": "1"}, reseller_id=SHOP)
        self.assertTrue((await self.kinds())["trial"])


class OwnerTrialIsolationTests(ShopCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.session.add_all([
            Plan(id=10, name="shop trial", price=0, is_active=False, is_trial=True, owner_reseller_id=SHOP),
            Plan(id=11, name="shop fixed", price=50, is_active=True, owner_reseller_id=SHOP),
            Plan(id=12, name="platform trial", price=0, is_active=False, is_trial=True),
            Plan(id=13, name="platform fixed", price=70, is_active=True),
        ])
        await self.session.commit()

    async def test_the_trial_switch_changes_only_the_platform_trial(self) -> None:
        await _apply_switch(self.session, key=TRIAL_KEY, enabled=True, shop_id=None)
        shop_trial, platform_trial = await self.session.get(Plan, 10), await self.session.get(Plan, 12)
        await self.session.refresh(shop_trial)
        await self.session.refresh(platform_trial)
        self.assertFalse(shop_trial.is_active)
        self.assertTrue(platform_trial.is_active)

    async def test_the_owner_trial_screen_shows_the_platform_trial(self) -> None:
        text, _markup = await _build_trial_screen(self.session)
        self.assertIn("platform trial", text)
        self.assertNotIn("shop trial", text)

    async def test_the_owner_plan_lists_leave_out_shop_plans(self) -> None:
        overview, _ = await users_plans_overview_view(self.session)
        fixed_list, _ = await users_fixed_list_view(self.session)
        for text in (overview, fixed_list):
            self.assertNotIn("shop fixed", text)
        self.assertIn("platform fixed", fixed_list)


if __name__ == "__main__":
    unittest.main()
