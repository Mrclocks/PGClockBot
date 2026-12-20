"""A shop edits its own plan's name, price, period, volume and order in its bot; never another shop's."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.bot.panel_history import panel_history
from app.db.models import BotUser, Plan
from app.services.notifications import _send_to_chats
from app.services.pg_quota import PgQuotaError
from app.services.plan_basic_fields import set_basic_field
from tests.chat_sim import ChatSim

SHOP_PLAN = 41
OTHER_SHOP_PLAN = 42
QUOTA = "app.services.plan_basic_fields.assert_user_plan_within_limits"


class SetBasicFieldTests(unittest.IsolatedAsyncioTestCase):
    def plan(self) -> Plan:
        return Plan(id=1, name="Gold", price=100, duration_days=30, data_limit_gb=10.0, sort_order=0)

    async def test_each_field_is_parsed_and_set(self) -> None:
        plan = self.plan()
        with patch(QUOTA, AsyncMock()):
            for code, text in (("name", " Silver "), ("price", "۱۲۰۰۰۰"), ("days", "60"), ("gb", "0"), ("sort", "-3")):
                await set_basic_field(AsyncMock(), plan, code, text, staff={})
        self.assertEqual(
            (plan.name, plan.price, plan.duration_days, plan.data_limit_gb, plan.sort_order),
            ("Silver", 120_000, 60, None, -3),
        )

    async def test_hostile_and_out_of_range_input_is_refused(self) -> None:
        plan = self.plan()
        with patch(QUOTA, AsyncMock()):
            for code, text in (
                ("name", "   "), ("price", "-1"), ("price", "abc"), ("price", "3000000000"),
                ("days", "-5"), ("days", "99999999"), ("gb", "nan"), ("gb", "-1"), ("gb", "1e9"), ("sort", "x"),
            ):
                with self.assertRaises(ValueError, msg=(code, text)):
                    await set_basic_field(AsyncMock(), plan, code, text, staff={})
        self.assertEqual((plan.name, plan.price, plan.duration_days, plan.data_limit_gb), ("Gold", 100, 30, 10.0))

    async def test_a_period_or_volume_the_shop_role_may_not_grant_is_refused(self) -> None:
        plan = self.plan()
        with patch(QUOTA, AsyncMock(side_effect=PgQuotaError("ویرایش پلن: بیش از سقف"))):
            for code in ("days", "gb"):
                with self.assertRaises(ValueError):
                    await set_basic_field(AsyncMock(), plan, code, "500", staff={})
        self.assertEqual((plan.duration_days, plan.data_limit_gb), (30, 10.0))


class ShopPlanCardFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        panel_history.clear()
        self.addCleanup(panel_history.clear)
        for patcher in (
            patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False)),
            patch(QUOTA, AsyncMock()),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.sim = ChatSim(5411)
        await self.sim.start_shop(staff=True)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            session.add(BotUser(id=901, telegram_id=9901, referral_code="shop901", role="reseller"))
            await session.flush()
            session.add_all([
                Plan(id=SHOP_PLAN, name="Gold", price=100_000, duration_days=30, owner_reseller_id=900, is_active=True),
                Plan(id=OTHER_SHOP_PLAN, name="Theirs", price=5, duration_days=30, owner_reseller_id=901, is_active=True),
            ])
            await session.commit()

    async def tap_data(self, data: str) -> None:
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="open", callback_data=data)]])
        await _send_to_chats(self.sim.bot, [self.sim.telegram_id], "پلن‌ها", markup=markup)
        await self.sim.tap("open")

    async def plan(self, plan_id: int) -> Plan:
        async with self.sim.Session() as session:
            return await session.get(Plan, plan_id)

    async def test_the_shop_changes_its_plan_price_from_the_card(self) -> None:
        await self.tap_data(f"res:plan:view:{SHOP_PLAN}")
        await self.sim.tap("قیمت")
        await self.sim.type("250000")
        self.assertEqual((await self.plan(SHOP_PLAN)).price, 250_000)
        latest = [m for m in self.sim.telegram.visible() if m.from_bot][-1]
        self.assertIn(f"res:plan:f:gb:{SHOP_PLAN}", [d for row in latest.inline for _t, d in row])

    async def test_a_wrong_value_is_refused_with_a_way_back(self) -> None:
        await self.tap_data(f"res:plan:view:{SHOP_PLAN}")
        await self.sim.tap("مدت (روز)")
        await self.sim.type("-4")
        latest = [m for m in self.sim.telegram.visible() if m.from_bot][-1]
        self.assertTrue(latest.buttons())
        self.assertEqual((await self.plan(SHOP_PLAN)).duration_days, 30)

    async def test_another_shops_plan_can_not_be_changed(self) -> None:
        await self.tap_data(f"res:plan:f:price:{OTHER_SHOP_PLAN}")
        self.assertTrue(self.sim.telegram.alerts)
        await self.sim.type("1")
        self.assertEqual((await self.plan(OTHER_SHOP_PLAN)).price, 5)

    async def test_the_shop_turns_on_extra_purchase_for_its_own_plan_only(self) -> None:
        await self.tap_data(f"res:plan:view:{SHOP_PLAN}")
        await self.sim.tap("خرید حجم/زمان اضافه")
        await self.sim.tap("خریداران بتوانند")
        self.assertTrue((await self.plan(SHOP_PLAN)).allow_buy_extra)
        await self.tap_data(f"pxo:t:{OTHER_SHOP_PLAN}")
        self.assertTrue(self.sim.telegram.alerts)
        self.assertFalse((await self.plan(OTHER_SHOP_PLAN)).allow_buy_extra)


if __name__ == "__main__":
    unittest.main()
