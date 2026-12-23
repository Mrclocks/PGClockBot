"""The owner manages customer and reseller plans in the bot, through the real dispatcher."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import func, select

from app.bot.handlers import admin_pg_nodes, reply_nav
from app.db.models import Plan, ResellerPlan
from tests.chat_sim import ChatSim, Shown

OWNER_TELEGRAM_ID = 5001
ADMIN_PANEL = "🛠 پنل ادمین"
GROUP_REQUIRED = "حداقل یک گروه الزامی است"
SAVED = "ذخیره شد"


class FakePanel:
    """The PasarGuard reads the plan screens make: two groups and two admin roles."""

    async def get_groups_simple(self) -> list[dict]:
        return [{"id": 3, "name": "gold"}, {"id": 4, "name": "silver"}]

    async def get_admin_roles_with_limits(self) -> list[dict]:
        return [{"id": 7, "name": "shop"}, {"id": 8, "name": "staff"}]

    async def get_admin_roles(self) -> list[dict]:
        return [{"id": 7, "name": "shop"}, {"id": 8, "name": "staff"}]

    async def get_user_templates_simple(self) -> list[dict]:
        return []


class PlansChatCase(unittest.IsolatedAsyncioTestCase):
    """The owner's chat, opened on the plans hub of the admin panel."""

    async def asyncSetUp(self) -> None:
        for patcher in (
            patch("app.bot.handlers.admin_plans.get_pg", lambda: FakePanel()),
            # Taps come faster than a person's; the flood guard would drop them.
            patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.sim = ChatSim(OWNER_TELEGRAM_ID)
        await self.sim.start(owner=True)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            session.add_all([
                Plan(id=21, name="<b>Basic</b>", price=50_000, duration_days=30, is_active=True),
                ResellerPlan(id=31, name="<i>Gold</i>", price=1000, plan_kind="subscription",
                             billing_mode="fixed", pg_group_ids="3", pg_role_id=7, is_active=True),
                ResellerPlan(id=32, name="Metered", price=0, plan_kind="subscription", billing_mode="payg",
                             price_per_gb=500, pg_group_ids="3", pg_role_id=7, is_active=True),
            ])
            await session.commit()
        await self.sim.type("/start")
        await self.sim.type(ADMIN_PANEL)
        await self.sim.tap("فروش و پلن‌ها")

    def latest(self) -> Shown:
        return [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]

    def callbacks(self) -> list[str]:
        return [data for row in self.latest().inline for _, data in row]

    async def press(self, data: str) -> None:
        """Send a callback the screen may not offer, as a stale or forged tap would."""
        await self.sim._tap(self.latest(), data)

    async def reseller_plan(self, plan_id: int) -> ResellerPlan:
        async with self.sim.Session() as session:
            return await session.get(ResellerPlan, plan_id)


class PlansHubTests(PlansChatCase):
    async def test_each_audience_lists_its_own_plans(self) -> None:
        await self.sim.tap("پلن‌های کاربران")
        self.assertIn("adm:plan:view:21", self.callbacks())
        await self.sim.tap("بازگشت")
        await self.sim.tap("پلن‌های نمایندگان")
        self.assertIn("adm:resplan:view:31", self.callbacks())
        self.assertIn("adm:resplan:view:32", self.callbacks())

    async def test_opening_an_audience_replaces_the_hub_with_one_screen(self) -> None:
        self.sim.telegram.begin_turn()
        await self.sim.tap("پلن‌های کاربران")
        self.assertEqual(len(self.sim.telegram.last_turn), 1)

    async def test_customer_plans_offer_every_customer_kind(self) -> None:
        await self.sim.tap("پلن‌های کاربران")
        for kind in ("trial", "custom", "wholesale"):
            self.assertIn(f"adm:plans:kind:users:{kind}", self.callbacks())

    async def test_reseller_plans_can_be_added_in_every_reseller_kind_but_wholesale(self) -> None:
        await self.sim.tap("پلن‌های نمایندگان")
        await self.sim.tap("افزودن پلن")
        self.assertEqual(
            self.latest().buttons()[:4], ["اشتراک ثابت", "اشتراک PAYG", "بسته حجم", "بسته کاربر"]
        )
        self.assertNotIn("عمده", " ".join(self.latest().buttons()))

    async def test_a_kind_screen_returns_to_the_customer_plans_not_to_settings(self) -> None:
        await self.sim.tap("پلن‌های کاربران")
        await self.sim.tap("تست")
        self.assertFalse([data for data in self.callbacks() if data.startswith("adm:st:")])
        await self.sim.tap("بازگشت")
        self.assertIn("پلن‌های کاربران", self.latest().text)


class ReplyKeyboardPlanTests(unittest.IsolatedAsyncioTestCase):
    async def test_add_plan_on_the_reply_keyboard_starts_the_plan_form(self) -> None:
        message = MagicMock(answer=AsyncMock())
        session, owner, state = MagicMock(), MagicMock(), MagicMock()
        with patch.object(reply_nav, "_deny_unless_owner", AsyncMock(return_value=True)), \
                patch("app.bot.handlers.admin_plan_editor.adm_plan_add", AsyncMock()) as form:
            await reply_nav._soft_admin(message, session, owner, "adm:plan:add", state)
        form.assert_awaited_once()
        self.assertEqual(form.await_args.args[1:], (state, owner))
        self.assertIs(form.await_args.kwargs["session"], session)


class CustomerPlanTests(PlansChatCase):
    async def open_basic(self) -> None:
        await self.sim.tap("پلن‌های کاربران")
        await self.sim.tap("Basic")

    async def test_the_plan_card_escapes_its_name_and_offers_every_edit(self) -> None:
        await self.open_basic()
        self.assertIn("&lt;b&gt;Basic&lt;/b&gt;", self.latest().text)
        self.assertNotIn("<b>Basic</b>", self.latest().text)
        for field in ("name", "price", "sort", "prefix", "suffix"):
            self.assertIn(f"adm:plan:edit:{field}:21", self.callbacks())

    async def test_the_plan_card_returns_to_the_customer_plans(self) -> None:
        await self.open_basic()
        await self.sim.tap("بازگشت")
        self.assertIn("پلن‌های کاربران", self.latest().text)

    async def test_deleting_a_plan_asks_first_and_then_removes_it(self) -> None:
        await self.open_basic()
        await self.sim.tap("حذف پلن")
        async with self.sim.Session() as session:
            self.assertIsNotNone(await session.get(Plan, 21))
        await self.sim.tap("تأیید حذف")
        async with self.sim.Session() as session:
            self.assertIsNone(await session.get(Plan, 21))


class ResellerPlanCreationTests(PlansChatCase):
    async def start_adding(self, kind: str, *answers: str) -> None:
        await self.sim.tap("پلن‌های نمایندگان")
        await self.sim.tap("افزودن پلن")
        await self.sim.tap(kind)
        for answer in answers:
            await self.sim.type(answer)

    async def test_a_payg_plan_is_saved_only_with_a_group_and_starts_with_the_safe_defaults(self) -> None:
        await self.start_adding("اشتراک PAYG", "Pro", "۱۲۰۰", "500")
        await self.sim.tap("تأیید گروه")
        self.assertEqual(self.sim.telegram.alerts[-1], GROUP_REQUIRED)
        await self.sim.tap("gold")
        await self.sim.tap("تأیید گروه")
        await self.sim.tap("ارث از دسته")
        self.assertEqual(self.sim.telegram.alerts[-1], SAVED)
        async with self.sim.Session() as session:
            plan = await session.scalar(select(ResellerPlan).where(ResellerPlan.name == "Pro"))
        self.assertEqual(
            (plan.billing_mode, plan.plan_kind, plan.price, plan.price_per_gb, plan.pg_group_ids, plan.pg_role_id),
            ("payg", "subscription", 1200, 500, "3", None),
        )
        self.assertEqual((plan.allow_pg_panel_access, plan.pg_login_allowed), (True, False))
        self.assertTrue(plan.limit_to_groups)
        self.assertFalse(plan.allow_buy_extra)
        self.assertEqual((plan.extra_gb_price, plan.extra_user_price), (0, 0))

    async def test_cancelling_the_wizard_creates_nothing_and_stops_reading_answers(self) -> None:
        await self.start_adding("اشتراک PAYG", "Abandoned")
        self.assertIn("انصراف", self.latest().buttons())
        await self.sim.tap("انصراف")
        await self.sim.type("1200")
        async with self.sim.Session() as session:
            count = await session.scalar(select(func.count()).select_from(ResellerPlan))
        self.assertEqual(count, 2)
        self.assertNotIn("نرخ هر گیگ", self.latest().text)

    async def test_a_fixed_plan_also_asks_for_groups_after_its_price(self) -> None:
        await self.start_adding("اشتراک ثابت", "Std", "900000")
        self.assertIn(GROUP_REQUIRED, self.latest().text)
        self.assertIn("adm:resplan:add:toggrp:3", self.callbacks())

    async def test_tapping_a_group_toggles_it_instead_of_restarting_the_wizard(self) -> None:
        await self.start_adding("اشتراک PAYG", "Pro", "0", "500")
        await self.sim.tap("silver")
        self.assertIn("✅ #4 — silver", self.latest().buttons())
        self.assertIn("تأیید گروه (1)", " ".join(self.latest().buttons()))


class ResellerPlanEditTests(PlansChatCase):
    async def open_plan(self, name: str) -> None:
        await self.sim.tap("پلن‌های نمایندگان")
        await self.sim.tap(name)

    async def test_the_plan_card_escapes_its_name_and_offers_the_panel_link_flag(self) -> None:
        await self.open_plan("Gold")
        self.assertIn("&lt;i&gt;Gold&lt;/i&gt;", self.latest().text)
        self.assertIn("adm:resplan:flag:sharepg:31", self.callbacks())
        self.assertFalse([data for data in self.callbacks() if data.startswith("adm:resplan:flag:pgadmin:")])

    async def test_a_new_panel_role_is_saved(self) -> None:
        await self.open_plan("Gold")
        await self.sim.tap("نقش پاسارگارد")
        await self.sim.tap("staff")
        self.assertEqual((await self.reseller_plan(31)).pg_role_id, 8)

    async def test_groups_cannot_be_cleared_and_a_new_choice_is_saved(self) -> None:
        await self.open_plan("Gold")
        await self.sim.tap("گروه PG")
        await self.sim.tap("gold")
        await self.sim.tap("تأیید")
        self.assertEqual(self.sim.telegram.alerts[-1], GROUP_REQUIRED)
        self.assertEqual((await self.reseller_plan(31)).pg_group_ids, "3")
        await self.sim.tap("silver")
        await self.sim.tap("تأیید")
        self.assertEqual(self.sim.telegram.alerts[-1], SAVED)
        self.assertEqual((await self.reseller_plan(31)).pg_group_ids, "4")

    async def test_extra_purchases_switch_on_for_a_fixed_plan_and_renew_from_capacity(self) -> None:
        await self.open_plan("Gold")
        await self.sim.tap("خرید حجم/کاربر اضافه")
        plan = await self.reseller_plan(31)
        self.assertTrue(plan.allow_buy_extra)
        self.assertEqual(plan.renew_pricing_mode, "from_capacity")

    async def test_extra_purchases_are_not_offered_and_refused_for_a_payg_plan(self) -> None:
        await self.open_plan("Metered")
        self.assertNotIn("adm:resplan:flag:buyextra:32", self.callbacks())
        await self.press("adm:resplan:flag:buyextra:32")
        self.assertEqual(self.sim.telegram.alerts[-1], "خرید حجم/کاربر اضافه فقط برای اشتراک ثابت است")
        self.assertFalse((await self.reseller_plan(32)).allow_buy_extra)


class PanelNodesEntryTests(PlansChatCase):
    async def test_the_node_list_button_reaches_the_node_screen(self) -> None:
        gate = AsyncMock(return_value=AsyncMock(allowed=True))
        render = AsyncMock()
        with patch.object(admin_pg_nodes, "_pg_object_gate", gate), \
                patch.object(admin_pg_nodes, "_render_nodes_list", render):
            await self.press("adm:pg:nodes")
        render.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
