"""The owner sets a reseller plan's volume, users, period and renewal price, in the bot as on the web."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from app.db.models import ResellerPlan
from app.services.reseller_plan_capacity import capacity_summary, set_capacity_field
from tests.test_bot_plan_management import PlansChatCase

OWNER = {"role": "admin", "pg_is_owner": True}


def _plan(**fields) -> ResellerPlan:
    values = {"id": 1, "name": "Gold", "plan_kind": "subscription", "included_gb": 0, "included_users": 0}
    values.update(fields)
    return ResellerPlan(**values)


class SetCapacityFieldTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_field_sets_its_own_column(self) -> None:
        plan = _plan()
        for code, value, attribute in (
            ("gb", 500, "included_gb"), ("users", 40, "included_users"),
            ("days", 30, "duration_days"), ("renew", 900_000, "renew_price"),
        ):
            await set_capacity_field(AsyncMock(), plan, code, value, staff=OWNER)
            self.assertEqual(getattr(plan, attribute), value)

    async def test_out_of_range_and_non_integer_values_are_refused(self) -> None:
        plan = _plan(included_gb=10)
        for value in (-1, 1_000_001, True, 2.5):
            with self.assertRaises(ValueError):
                await set_capacity_field(AsyncMock(), plan, "gb", value, staff=OWNER)
        self.assertEqual(plan.included_gb, 10)

    async def test_packs_and_the_current_capacity_plan_have_no_capacity_of_their_own(self) -> None:
        for kind in ("addon_volume", "addon_users", "current_capacity"):
            with self.assertRaises(ValueError):
                await set_capacity_field(AsyncMock(), _plan(plan_kind=kind), "gb", 5, staff=OWNER)

    async def test_a_limited_install_may_not_grant_more_than_its_own_caps(self) -> None:
        snapshot = {"restricted": True, "account_data_limit": 100 * 1024**3, "max_users": 50}
        plan = _plan(included_users=10)
        limited = {"role": "admin", "pg_is_owner": False}
        with patch("app.services.reseller_plan_capacity.load_staff_limit_snapshot", AsyncMock(return_value=snapshot)):
            with self.assertRaises(ValueError):
                await set_capacity_field(AsyncMock(), plan, "gb", 101, staff=limited)
            with self.assertRaises(ValueError):
                await set_capacity_field(AsyncMock(), plan, "users", 51, staff=limited)
            await set_capacity_field(AsyncMock(), plan, "gb", 100, staff=limited)
            with self.assertRaises(ValueError):
                await set_capacity_field(AsyncMock(), plan, "users", 5, staff=None)
        self.assertEqual((plan.included_gb, plan.included_users), (100, 10))

    def test_the_card_says_unlimited_for_zero(self) -> None:
        text = " ".join(capacity_summary(_plan(duration_days=0, renew_price=0), currency="تومان"))
        self.assertIn("نامحدود", text)
        self.assertIn("بدون انقضا", text)
        self.assertIn("همان قیمت ورود", text)


class BotCapacityFlowTests(PlansChatCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        patcher = patch(
            "app.bot.handlers.reseller_plan_capacity_admin.platform_pg_quota_staff",
            AsyncMock(return_value=OWNER),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_the_volume_is_set_from_the_plan_card(self) -> None:
        await self.press("adm:resplan:view:31")
        self.assertIn("adm:resplan:cap:gb:31", self.callbacks())
        await self.sim.tap("حجم (گیگ)")
        await self.sim.type("۲۵۰")
        self.assertEqual((await self.reseller_plan(31)).included_gb, 250)
        self.assertIn("250 گیگ", self.latest().text.replace("٬", ""))
        self.assertIn("adm:resplan:cap:gb:31", self.callbacks())

    async def test_a_wrong_value_keeps_the_step_and_offers_the_way_back(self) -> None:
        await self.press("adm:resplan:view:31")
        await self.sim.tap("مدت (روز)")
        await self.sim.type("سی روز")
        self.assertTrue(self.latest().buttons())
        await self.sim.type("99999")
        self.assertTrue(self.latest().buttons())
        await self.sim.type("30")
        self.assertEqual((await self.reseller_plan(31)).duration_days, 30)

    async def test_a_pack_card_offers_no_capacity_and_a_forged_tap_changes_nothing(self) -> None:
        async with self.sim.Session() as session:
            session.add(ResellerPlan(id=33, name="Pack", price=100, plan_kind="addon_volume", addon_gb=10))
            await session.commit()
        await self.press("adm:resplan:view:33")
        self.assertFalse([data for data in self.callbacks() if data.startswith("adm:resplan:cap:")])
        await self.press("adm:resplan:cap:gb:33")
        await self.sim.type("500")
        self.assertEqual((await self.reseller_plan(33)).included_gb or 0, 0)


if __name__ == "__main__":
    unittest.main()
