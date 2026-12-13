"""A shop with a single category opens on that category's plans; with more it shows the categories first."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers import shop
from app.db.models import Base, BotUser, Plan, PlanCategory, PlanCategorySales
from app.services.users import reset_shop_reseller_id, set_shop_reseller_id
from tests.postgres_support import add_rows, scoped_async_engine

SHOP = 2
OTHER_SHOP = 3
UI = {"wholesale_enabled": "1"}


def _callbacks(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


def _plan(plan_id: int, category_id: int | None, owner: int = SHOP) -> Plan:
    return Plan(id=plan_id, name=f"پلن {plan_id}", price=1000, duration_days=30, data_limit_gb=10,
                owner_reseller_id=owner, category_id=category_id, is_active=True)


class SingleMenuCategoryTests(unittest.TestCase):
    def test_only_a_lone_category_without_other_plans_is_skipped(self) -> None:
        one, two = SimpleNamespace(id=1), SimpleNamespace(id=2)
        self.assertIs(shop.single_menu_category([one], include_uncategorized=False), one)
        self.assertIsNone(shop.single_menu_category([one], include_uncategorized=True))
        self.assertIsNone(shop.single_menu_category([one, two], include_uncategorized=False))
        self.assertIsNone(shop.single_menu_category([], include_uncategorized=False))


class SingleCategoryShopTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        await add_rows(self.session, [
            BotUser(id=SHOP, telegram_id=102, referral_code="shop", role="reseller"),
            BotUser(id=OTHER_SHOP, telegram_id=103, referral_code="other", role="reseller"),
            PlanCategory(id=10, name="ویژه", description="سرعت <بالا>", audience="users", owner_reseller_id=SHOP, is_active=True),
            PlanCategory(id=11, name="اقتصادی", audience="users", owner_reseller_id=SHOP, is_active=True),
            # Another shop's category never counts towards this shop's menu.
            PlanCategory(id=20, name="دیگری", audience="users", owner_reseller_id=OTHER_SHOP, is_active=True),
            PlanCategorySales(category_id=10, custom_enabled=True, custom_position="top", custom_template_id=7),
            _plan(1, 10),
            _plan(9, 20, owner=OTHER_SHOP),
        ])
        await self.session.commit()
        self.token = set_shop_reseller_id(SHOP)
        self.edits: list[tuple[str, object]] = []

        async def edit(_message, text, reply_markup=None, **_kw):
            self.edits.append((text, reply_markup))

        patcher = patch.object(shop, "safe_edit_text", edit)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def asyncTearDown(self) -> None:
        reset_shop_reseller_id(self.token)
        await self.session.close()
        await self.engine.dispose()

    async def _open_shop(self, *, trial_on: bool = False) -> list[str]:
        plans = list(await shop.list_active_plans(self.session, include_trial=False))
        cats, include_other = await shop._shop_category_menu(self.session, plans)
        await shop.present_shop_kind_picker(
            MagicMock(), ui=dict(UI), body="", fixed_on=True, trial_on=trial_on, custom_on=False,
            wholesale_on=True, categories=cats, include_uncategorized=include_other, mode="edit",
            session=self.session, fixed_plans=plans,
        )
        return _callbacks(self.edits[-1][1])

    async def test_one_category_opens_on_its_plans_with_its_sale_buttons(self) -> None:
        callbacks = await self._open_shop(trial_on=True)
        self.assertFalse([c for c in callbacks if c.startswith("shop:cat:")])
        self.assertTrue(any(c.endswith(":1") and "plan" in c for c in callbacks), callbacks)
        self.assertIn("shop:kind:trial", callbacks)
        self.assertIn("shop:catcustom:10", callbacks)
        self.assertIn("shop:wholesale:cat:10", callbacks)
        self.assertNotIn("shop:kind:wholesale", callbacks)
        self.assertEqual(callbacks[-1], "menu:home")
        self.assertLess(callbacks.index("shop:kind:trial"), callbacks.index("shop:catcustom:10"))

    async def test_one_category_screen_names_the_category_and_its_description(self) -> None:
        await self._open_shop()
        text = self.edits[-1][0]
        self.assertIn("<b>ویژه</b>", text)
        self.assertIn("سرعت &lt;بالا&gt;", text)
        self.assertLess(text.index("ویژه"), text.index(shop.CATEGORY_PICK_TEXT))

    async def test_category_plan_list_shows_the_category_description(self) -> None:
        self.session.add(_plan(2, 11))
        await self.session.commit()
        callback = MagicMock(data="shop:cat:10", answer=AsyncMock())
        state = MagicMock(update_data=AsyncMock(), get_data=AsyncMock(return_value={}))
        with patch.object(shop, "_answer_shop_maintenance", AsyncMock(return_value=False)), patch.object(
            shop, "get_all_settings", AsyncMock(return_value=dict(UI))
        ), patch.object(shop, "list_customer_services", AsyncMock(return_value=[])), patch(
            "app.bot.menu_nav.set_shop_step", AsyncMock()
        ):
            await shop.shop_category_pick(callback, self.session, MagicMock(id=5), state)
        text = self.edits[-1][0]
        self.assertIn("ویژه", text)
        self.assertIn("سرعت &lt;بالا&gt;", text)

    async def test_two_categories_or_uncategorized_plans_keep_the_category_step(self) -> None:
        for extra in (_plan(2, 11), _plan(3, None)):
            with self.subTest(plan=extra.id):
                self.session.add(extra)
                await self.session.commit()
                callbacks = await self._open_shop()
                self.assertIn("shop:cat:10", callbacks)
                await self.session.delete(extra)
                await self.session.commit()

    async def test_opening_the_lone_category_shows_the_shop_screen_not_a_copy(self) -> None:
        callback = MagicMock(data="shop:cat:10", answer=AsyncMock())
        state = MagicMock(update_data=AsyncMock(), get_data=AsyncMock(return_value={}))
        with patch.object(shop, "_answer_shop_maintenance", AsyncMock(return_value=False)), patch.object(
            shop, "get_all_settings", AsyncMock(return_value=dict(UI))
        ), patch.object(shop, "list_customer_services", AsyncMock(return_value=[])), patch(
            "app.bot.menu_nav.set_shop_step", AsyncMock()
        ):
            await shop.shop_category_pick(callback, self.session, MagicMock(id=5), state)
        text, markup = self.edits[-1]
        self.assertIn("فروشگاه", text)
        self.assertEqual(_callbacks(markup)[-1], "menu:home")

    async def test_wholesale_with_one_category_lists_its_plans_and_returns_to_the_shop(self) -> None:
        plans = list(await shop.list_active_plans(self.session, include_trial=False))
        _text, markup = await shop._wholesale_menu(self.session, dict(UI), plans)
        callbacks = _callbacks(markup)
        self.assertFalse([c for c in callbacks if c.startswith("shop:wholesale:cat:")])
        self.assertEqual(callbacks[-1], "shop:list")


if __name__ == "__main__":
    unittest.main()
