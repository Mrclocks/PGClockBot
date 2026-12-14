"""A customer opens the shop: one message, its buttons inline, the menu keyboard left alone."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from aiogram.methods import EditMessageText

from app.db.models import Plan, PlanCategory, ResellerPlan, Setting
from app.services.users import clear_settings_cache
from tests.chat_sim import _SEND_TYPES, ChatSim, Shown
from tests.postgres_support import add_rows

CUSTOMER_TELEGRAM_ID = 6101
SHOP = "🟢🛒 خرید سرویس"


class ShopEntryCase(unittest.IsolatedAsyncioTestCase):
    settings: dict[str, str] = {"trial_enabled": "1", "wholesale_enabled": "1"}

    async def asyncSetUp(self) -> None:
        # Taps come faster than a person's; the flood guard would drop them.
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(CUSTOMER_TELEGRAM_ID, name="Customer")
        await self.sim.start(owner=False)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            await add_rows(session, [
                PlanCategory(id=1, name="Economy", audience="users", is_active=True),
                PlanCategory(id=2, name="Premium", audience="users", is_active=True),
                Plan(id=11, name="Eco 30", price=100_000, duration_days=30, category_id=1, is_active=True),
                Plan(id=12, name="Pro 30", price=300_000, duration_days=30, category_id=2, is_active=True),
                Plan(id=13, name="Trial", price=0, duration_days=1, is_trial=True, is_active=True),
                ResellerPlan(id=41, name="Shop plan", price=1000, plan_kind="subscription", billing_mode="fixed",
                             pg_group_ids="3", pg_role_id=7, is_active=True),
                *(Setting(key=key, value=value) for key, value in self.settings.items()),
            ])
            await session.commit()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        await self.sim.type("/start")
        self.menu = self.sim.telegram.keyboard

    def latest(self) -> Shown:
        return [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]

    def callbacks(self) -> list[str]:
        return [data for row in self.latest().inline for _, data in row]

    def sent_this_turn(self) -> list:
        return [request for request in self.requests_this_turn() if isinstance(request, _SEND_TYPES)]

    def requests_this_turn(self) -> list:
        return self.sim.telegram.requests[self.turn_start:]

    def begin_turn(self) -> None:
        self.turn_start = len(self.sim.telegram.requests)


class ShopEntryTests(ShopEntryCase):
    async def test_opening_the_shop_sends_one_message_with_inline_buttons(self) -> None:
        self.begin_turn()
        await self.sim.type(SHOP)
        sent = self.sent_this_turn()
        self.assertEqual(len(sent), 1, [getattr(request, "text", "") for request in sent])
        self.assertIn("فروشگاه", self.latest().text)
        self.assertTrue(self.latest().inline)

    async def test_the_menu_keyboard_stays_as_it_was(self) -> None:
        await self.sim.type(SHOP)
        self.assertEqual(self.sim.telegram.keyboard, self.menu)
        self.assertEqual(len(self.sim.telegram.keyboard_carriers()), 1, self.sim.screen())

    async def test_the_shop_offers_its_categories_and_every_enabled_kind(self) -> None:
        await self.sim.type(SHOP)
        for data in ("shop:cat:1", "shop:cat:2", "shop:kind:trial", "shop:kind:wholesale"):
            self.assertIn(data, self.callbacks())

    async def test_going_back_from_a_category_redraws_the_shop_in_place(self) -> None:
        await self.sim.type(SHOP)
        shop_message = self.latest().message_id
        await self.sim.tap("Economy")
        self.begin_turn()
        await self.sim.tap("بازگشت")
        self.assertEqual(self.sent_this_turn(), [])
        edits = [r for r in self.requests_this_turn() if isinstance(r, EditMessageText)]
        self.assertEqual([edit.message_id for edit in edits], [shop_message])
        self.assertIn("shop:cat:2", self.callbacks())


class CustomerMenuTests(ShopEntryCase):
    settings = {**ShopEntryCase.settings, "show_reseller_apply": "1"}

    async def test_every_menu_button_opens_one_inline_message_and_keeps_the_menu(self) -> None:
        labels = [label for row in self.menu for label in row if "شروع مجدد" not in label]
        self.assertTrue(any("نمایندگی" in label for label in labels), labels)
        for label in labels:
            with self.subTest(label=label):
                self.begin_turn()
                await self.sim.type(label)
                self.assertEqual(len(self.sent_this_turn()), 1, self.sim.screen())
                self.assertTrue(self.latest().inline, self.sim.screen())
                self.assertEqual(self.sim.telegram.keyboard, self.menu)
                self.assertEqual(len(self.sim.telegram.keyboard_carriers()), 1, self.sim.screen())


class ShopKindsOffTests(ShopEntryCase):
    settings = {"trial_enabled": "0", "wholesale_enabled": "0"}

    async def test_switched_off_kinds_are_not_offered(self) -> None:
        await self.sim.type(SHOP)
        self.assertNotIn("shop:kind:trial", self.callbacks())
        self.assertNotIn("shop:kind:wholesale", self.callbacks())
        self.assertIn("shop:cat:1", self.callbacks())


if __name__ == "__main__":
    unittest.main()
