"""Categories of the plans for representatives look and work in the bot as the customers' categories do."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers import child_apply_bot, reseller, shop
from app.bot.reseller_catalog import apply_category, apply_home
from app.db.models import BotUser, ChildPackage, Plan, PlanCategory, ResellerPlan, Role
from app.services import bot_feedback_texts as feedback
from app.services.child_applications import UNAVAILABLE
from app.services.child_packages import PackageValues, offered_groups
from app.services.child_sales import sales_state
from tests.postgres_support import PostgresTestCase
from tests.test_child_applications_bot import BotSalesCase


def _data(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class OwnerPlansTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.addAsyncCleanup(self.session.close)

    async def add(self, *rows: object) -> None:
        self.session.add_all(rows)
        await self.session.commit()

    async def category(self, name: str, audience: str = "resellers", **values) -> PlanCategory:
        category = PlanCategory(name=name, audience=audience, **{"is_active": True, **values})
        await self.add(category)
        return category

    async def plan(self, name: str, category: PlanCategory | None = None, **values) -> ResellerPlan:
        plan = ResellerPlan(name=name, price=1000, is_active=True, category_id=category.id if category else None, **values)
        await self.add(plan)
        return plan

    async def test_the_first_step_lists_what_each_category_is(self) -> None:
        gold = await self.category("طلایی", description="برای فروش <زیاد>", button_style="success", icon_custom_emoji_id="77")
        await self.plan("الف", gold)
        await self.plan("ب", await self.category("نقره‌ای"))
        await self.plan("ج")
        text, markup = await apply_home(self.session, {})
        self.assertIn("برای فروش &lt;زیاد&gt;", text)
        self.assertIn(feedback.PICK_CATEGORY_BELOW, text)
        self.assertEqual(_data(markup)[-2:], ["resapply:cat:none", "menu:home"])
        first = markup.inline_keyboard[0]
        self.assertEqual(len(first), 2, "two in a row, like the shop")
        self.assertEqual((first[0].style, first[0].icon_custom_emoji_id), ("success", "77"))

    async def test_a_category_shows_its_description_above_its_plans(self) -> None:
        gold = await self.category("طلا <یک>", description="توضیح دسته")
        await self.plan("الف", gold, description="توضیح پلن")
        await self.plan("ب", await self.category("نقره‌ای"))
        text, markup = await apply_category(self.session, {}, str(gold.id))
        self.assertLess(text.index("توضیح دسته"), text.index(feedback.PICK_PLAN_BELOW))
        self.assertLess(text.index(feedback.PICK_PLAN_BELOW), text.index("توضیح پلن"))
        self.assertIn("طلا &lt;یک&gt;", text)
        self.assertEqual(_data(markup)[-1], "resapply:home")

    async def test_a_single_category_opens_on_its_plans(self) -> None:
        only = await self.category("طلایی", description="توضیح دسته")
        plan = await self.plan("الف", only)
        for text, markup in (await apply_home(self.session, {}), await apply_category(self.session, {}, str(only.id))):
            self.assertIn("توضیح دسته", text)
            self.assertEqual(_data(markup), [f"resapply:plan:{plan.id}", "menu:home"])
        await self.plan("ب")
        self.assertIn(f"resapply:cat:{only.id}", _data((await apply_home(self.session, {}))[1]))

    async def test_a_category_that_is_off_or_of_another_list_is_not_opened(self) -> None:
        off = await self.category("خاموش", is_active=False)
        users = await self.category("کاربر", audience="users")
        await self.plan("الف", off)
        await self.plan("ب", await self.category("روشن"))
        for raw in (str(off.id), str(users.id), "x", ""):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, feedback.CATEGORY_NOT_FOUND):
                await apply_category(self.session, {}, raw)
        with self.assertRaisesRegex(ValueError, feedback.NO_PLANS_IN_CATEGORY):
            await apply_category(self.session, {}, "none")

    async def test_the_two_lists_say_and_show_the_same_for_the_same_categories(self) -> None:
        for audience in ("users", "resellers"):
            for name in ("الف", "ب"):
                category = await self.category(name, audience=audience, description=f"توضیح {name}", button_style="danger")
                await self.add(
                    Plan(name=f"پلن {name}", price=1000, duration_days=30, is_active=True, category_id=category.id)
                    if audience == "users" else
                    ResellerPlan(name=f"پلن {name}", price=1000, is_active=True, category_id=category.id)
                )
        plans = list(await shop.list_active_plans(self.session, include_trial=False))
        categories, other = await shop._shop_category_menu(self.session, plans)
        shown = AsyncMock()
        with patch.object(shop, "safe_edit_text", shown):
            await shop.present_shop_kind_picker(
                MagicMock(), ui={}, body=shop._shop_picker_copy(use_categories=True)[0], fixed_on=True, trial_on=False,
                custom_on=False, wholesale_on=False, categories=categories, include_uncategorized=other, mode="edit",
                session=self.session, fixed_plans=plans,
            )
        text, markup = await apply_home(self.session, {})
        users = shown.await_args

        def looks(keyboard) -> list[list[tuple]]:
            return [[(b.text, b.style) for b in row] for row in keyboard.inline_keyboard[:-1]]

        self.assertEqual(text.split("━\n", 1)[1], users.args[1].split("━\n", 1)[1])
        self.assertEqual(looks(markup), looks(users.kwargs["reply_markup"]))

    async def test_the_tap_shows_the_screen_or_its_reason(self) -> None:
        user = BotUser(telegram_id=5, role=Role.USER.value, referral_code="u5")
        await self.add(user)
        await self.plan("ب", await self.category("روشن", description="توضیح دسته"))
        for data, alert in ((f"resapply:cat:{999}", True), ("resapply:home", False)):
            callback = MagicMock(data=data, answer=AsyncMock())
            handler = reseller.resapply_category if alert else reseller.resapply_home
            with patch.object(reseller, "safe_edit_text", AsyncMock()) as edited:
                await handler(callback, self.session, user)
            if alert:
                edited.assert_not_awaited()
                self.assertTrue(callback.answer.await_args.kwargs["show_alert"])
            else:
                self.assertIn("توضیح دسته", edited.await_args.args[1])


class ShopPackagesTests(BotSalesCase):
    async def category(self, name: str, **values) -> int:
        async with self.Session() as session:
            category = PlanCategory(
                name=name, owner_reseller_id=self.parent.shop_id, audience="children", **{"is_active": True, **values}
            )
            session.add(category)
            await session.commit()
            return int(category.id)

    async def card(self, package_id: int) -> MagicMock:
        async def show(callback, session, _user, **more) -> None:
            await child_apply_bot.package_card(callback, session, **more)

        return await self.tap(show, f"resapply:plan:{package_id}", state=self.state)

    async def test_a_single_category_shows_its_description_and_its_look(self) -> None:
        category_id = await self.category("طلایی", description="توضیح <دسته>", button_style="danger", icon_custom_emoji_id="9")
        await self.put(ChildPackage, self.offer, category_id=category_id, description="توضیح پلن")
        await self.home()
        self.assertIn("توضیح &lt;دسته&gt;", self.text())
        self.assertIn("توضیح پلن", self.text())
        async with self.Session() as session:
            groups = await offered_groups(session, self.parent.shop_id)
        button = child_apply_bot._package_rows(groups[0], {})[0][0]
        self.assertEqual((button.style, button.icon_custom_emoji_id), ("danger", "9"))

    async def test_a_package_waits_while_its_category_is_off(self) -> None:
        off, on = await self.category("خاموش"), await self.category("روشن")
        hidden = await self.package(PackageValues(name="پنهان", gb=5, users=5, price=1, category_id=off))
        shown = await self.package(PackageValues(name="پیدا", gb=5, users=5, price=1, category_id=on))
        await self.put(PlanCategory, off, is_active=False)
        async with self.Session() as session:
            offered = {int(p.id) for group in await offered_groups(session, self.parent.shop_id) for p in group.packages}
        self.assertEqual(offered, {shown, self.offer})
        self.assertNotIn(hidden, offered)
        # Neither an old button nor the request itself reaches it.
        callback = await self.card(hidden)
        self.assertTrue(callback.answer.await_args.kwargs["show_alert"])
        self.shown.assert_not_awaited()
        with self.assertRaisesRegex(ValueError, UNAVAILABLE):
            await self.ask(package_id=hidden)

    async def test_what_is_hidden_with_its_category_does_not_count_as_offered(self) -> None:
        off, on = await self.category("خاموش"), await self.category("روشن")
        await self.package(PackageValues(name="پنهان", gb=5, users=5, price=1, category_id=off))
        await self.put(PlanCategory, off, is_active=False)
        await self.put(ChildPackage, self.offer, category_id=on, gb=900)
        async with self.Session() as session:
            self.assertFalse((await sales_state(session, await self.staff())).is_open)

    async def test_back_from_a_package_returns_to_its_own_list(self) -> None:
        first, second = await self.category("یک"), await self.category("دو")
        await self.put(ChildPackage, self.offer, category_id=first)
        await self.package(PackageValues(name="دیگر", gb=5, users=5, price=1, category_id=second))
        await self.card(self.offer)
        self.assertIn(f"resapply:cat:{first}", self.buttons())
        await self.tap(child_apply_bot.category, f"resapply:cat:{first}")
        self.assertEqual(set(self.buttons()), {f"resapply:plan:{self.offer}", "resapply:home"})
        # With one list left, that list is the first screen and leads to the menu.
        await self.put(PlanCategory, second, is_active=False)
        await self.tap(child_apply_bot.category, f"resapply:cat:{first}")
        self.assertIn("menu:home", self.buttons())


if __name__ == "__main__":
    unittest.main()
