"""A plan category can sell its own custom plan and wholesale terms, only inside its own shop."""

from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import (
    Base,
    BotUser,
    Order,
    Plan,
    PlanCategory,
    PlanCategorySales,
    ResellerSetting,
)
from app.services.category_sales import (
    CUSTOM_POSITION_TOP,
    CUSTOM_UNAVAILABLE_IN_CATEGORY,
    category_wholesale_ui,
    custom_category_ids,
    custom_scope,
)
from app.services.category_sales_admin import parse_category_wholesale_form, save_category_wholesale
from app.services.orders import create_custom_order, create_wholesale_order
from app.services.users import _SETTINGS_CACHE, reset_shop_reseller_id, set_shop_reseller_id
from tests.postgres_support import add_rows, scoped_async_engine, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
SHOP = 2
OTHER_SHOP = 3
SHOP_SETTINGS = {
    "custom_plan_enabled": "1",
    "custom_plan_price_per_gb": "100",
    "custom_plan_price_per_day": "10",
    "custom_plan_min_gb": "1",
    "custom_plan_max_gb": "50",
    "wholesale_enabled": "1",
    "wholesale_min_qty": "2",
    "wholesale_max_qty": "10",
    "wholesale_tiers": json.dumps([{"min": 2, "percent": 5}]),
}


class CategoryCustomSalesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        await add_rows(self.session, [
            BotUser(id=SHOP, telegram_id=102, referral_code="shop", role="reseller"),
            BotUser(id=OTHER_SHOP, telegram_id=103, referral_code="other", role="reseller"),
            BotUser(id=1, telegram_id=101, referral_code="buyer", reseller_id=SHOP),
            PlanCategory(id=10, name="اقتصادی", audience="users", owner_reseller_id=SHOP, is_active=True),
            PlanCategory(id=11, name="ویژه", audience="users", owner_reseller_id=SHOP, is_active=True),
            PlanCategory(id=20, name="دیگری", audience="users", owner_reseller_id=OTHER_SHOP, is_active=True),
            PlanCategory(id=30, name="نماینده", audience="resellers", owner_reseller_id=SHOP, is_active=True),
            PlanCategorySales(
                category_id=10, custom_enabled=True, custom_position=CUSTOM_POSITION_TOP,
                custom_price_per_gb=50, custom_max_gb=20, custom_template_id=7,
                wholesale_min_qty=5, wholesale_tiers=json.dumps([{"min": 5, "percent": 20}]),
            ),
            PlanCategorySales(category_id=11, custom_enabled=False),
            PlanCategorySales(category_id=20, custom_enabled=True, custom_template_id=8),
            PlanCategorySales(category_id=30, custom_enabled=True, custom_template_id=9),
            Plan(id=1, name="P", price=1000, duration_days=30, data_limit_gb=1,
                 owner_reseller_id=SHOP, is_active=True, category_id=10),
            Plan(id=2, name="Q", price=1000, duration_days=30, data_limit_gb=1,
                 owner_reseller_id=SHOP, is_active=True),
            ResellerSetting(reseller_user_id=SHOP, key="custom_plan_group_ids", value="3"),
        ])
        await self.session.commit()
        _SETTINGS_CACHE.clear()
        self.token = set_shop_reseller_id(SHOP)

    async def asyncTearDown(self) -> None:
        reset_shop_reseller_id(self.token)
        await self.session.close()
        await self.engine.dispose()

    def _patches(self):
        return (
            patch("app.services.users.get_all_settings", AsyncMock(return_value=dict(SHOP_SETTINGS))),
            patch("app.services.orders.assert_provision_create", AsyncMock()),
            patch("app.services.orders.require_purchase_contact", AsyncMock()),
        )

    async def _custom(self, *, gb: int, category_id: int | None) -> Order:
        settings, gate, contact = self._patches()
        with settings, gate, contact:
            return await create_custom_order(
                self.session, user_id=1, data_limit_gb=gb, duration_days=10, category_id=category_id,
            )

    async def _wholesale(self, *, plan_id: int, quantity: int) -> Order:
        settings, gate, contact = self._patches()
        with settings, gate, contact, patch("app.services.orders._assert_plan_volume_available", AsyncMock()), patch(
            "app.services.orders._assert_shop_can_afford_plan", AsyncMock()
        ):
            return await create_wholesale_order(self.session, user_id=1, plan_id=plan_id, quantity=quantity)

    async def test_custom_order_in_a_category_uses_its_prices_link_and_category(self) -> None:
        order = await self._custom(gb=10, category_id=10)
        plan = await self.session.get(Plan, order.plan_id)
        self.assertEqual(plan.category_id, 10)
        self.assertEqual(order.amount, 10 * 50 + 10 * 10)
        self.assertEqual(plan.pg_template_id, 7)
        self.assertIsNone(plan.pg_group_ids)

    async def test_custom_order_without_a_category_keeps_the_shop_terms(self) -> None:
        order = await self._custom(gb=10, category_id=None)
        plan = await self.session.get(Plan, order.plan_id)
        self.assertIsNone(plan.category_id)
        self.assertEqual(order.amount, 10 * 100 + 10 * 10)
        self.assertEqual(plan.pg_group_ids, "3")

    async def test_category_volume_limit_is_enforced(self) -> None:
        with self.assertRaises(ValueError):
            await self._custom(gb=30, category_id=10)
        self.assertEqual(await self.session.scalar(select(func.count(Order.id))), 0)

    async def test_other_shop_disabled_and_reseller_categories_are_refused(self) -> None:
        for category_id in (20, 11, 30, 999):
            with self.subTest(category_id=category_id):
                with self.assertRaisesRegex(ValueError, CUSTOM_UNAVAILABLE_IN_CATEGORY):
                    await self._custom(gb=5, category_id=category_id)
        self.assertEqual(await self.session.scalar(select(func.count(Order.id))), 0)

    async def test_scope_reports_position_and_only_own_categories_are_listed(self) -> None:
        scope = await custom_scope(self.session, SHOP_SETTINGS, category_id=10, shop_id=SHOP)
        self.assertEqual(scope.position, CUSTOM_POSITION_TOP)
        self.assertEqual(await custom_category_ids(self.session, SHOP_SETTINGS, shop_id=SHOP), {10})
        self.assertEqual(await custom_category_ids(self.session, SHOP_SETTINGS, shop_id=OTHER_SHOP), {20})

    async def test_wholesale_uses_the_plan_category_terms(self) -> None:
        with self.assertRaisesRegex(ValueError, "تعداد"):
            await self._wholesale(plan_id=1, quantity=3)
        order = await self._wholesale(plan_id=1, quantity=5)
        self.assertEqual(order.discount_amount, 1000)
        self.assertEqual(order.amount, 4000)

    async def test_wholesale_of_an_uncategorized_plan_keeps_the_shop_terms(self) -> None:
        order = await self._wholesale(plan_id=2, quantity=2)
        self.assertEqual(order.discount_amount, 100)
        ui = await category_wholesale_ui(self.session, SHOP_SETTINGS, category_id=None)
        self.assertEqual(ui["wholesale_min_qty"], "2")


class CategoryWholesaleFormTests(unittest.TestCase):
    def test_empty_form_keeps_every_shop_value(self) -> None:
        data = parse_category_wholesale_form({})
        self.assertEqual((data.min_qty, data.max_qty, data.tiers), (None, None, None))

    def test_hostile_and_out_of_range_numbers_are_refused(self) -> None:
        for form in (
            {"wholesale_max_qty": "0"},
            {"wholesale_min_qty": "nan"},
            {"wholesale_min_qty": "1e9"},
            {"wholesale_min_qty": "-3"},
            {"wholesale_min_qty": "10", "wholesale_max_qty": "5"},
            {"wholesale_own_tiers": "1", "tier_min_1": "5"},
            {"wholesale_own_tiers": "1", "tier_min_1": "5", "tier_pct_1": "101"},
        ):
            with self.subTest(form=form), self.assertRaises(ValueError):
                parse_category_wholesale_form(form)

    def test_valid_form_is_parsed(self) -> None:
        data = parse_category_wholesale_form(
            {"wholesale_min_qty": "3", "wholesale_own_tiers": "1", "tier_min_1": "3", "tier_pct_1": "10"}
        )
        self.assertEqual(data.min_qty, 3)
        self.assertEqual(json.loads(data.tiers), [{"min": 3, "percent": 10}])


class CategoryWholesaleSaveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        await add_rows(self.session, [
            BotUser(id=SHOP, telegram_id=102, referral_code="shop", role="reseller"),
            PlanCategory(id=10, name="اقتصادی", audience="users", owner_reseller_id=SHOP, is_active=True),
            PlanCategorySales(category_id=10, custom_enabled=True, custom_price_per_gb=70),
        ])
        await self.session.commit()

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    async def test_saving_wholesale_terms_keeps_the_categorys_custom_plan(self) -> None:
        category = await self.session.get(PlanCategory, 10)
        await save_category_wholesale(self.session, category, parse_category_wholesale_form({"wholesale_min_qty": "4"}))
        await save_category_wholesale(self.session, category, parse_category_wholesale_form({"wholesale_max_qty": "9"}))
        rows = (await self.session.scalars(select(PlanCategorySales))).all()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0].wholesale_min_qty, rows[0].wholesale_max_qty), (None, 9))
        self.assertEqual((rows[0].custom_enabled, rows[0].custom_price_per_gb), (True, 70))


class CategorySalesMigrationTests(unittest.TestCase):
    def test_upgrade_twice_keeps_rows_and_downgrade_removes_the_table(self) -> None:
        path = ROOT / "alembic/versions/0157_plan_category_sales.py"
        spec = importlib.util.spec_from_file_location("plan_category_sales_migration", path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE plan_categories (id INTEGER PRIMARY KEY)"))
            conn.execute(sa.text("INSERT INTO plan_categories (id) VALUES (1)"))
            with Operations.context(MigrationContext.configure(conn)):
                module.upgrade()
            conn.execute(sa.text("INSERT INTO plan_category_sales (category_id) VALUES (1)"))
            with Operations.context(MigrationContext.configure(conn)):
                module.upgrade()
            row = conn.execute(sa.text("SELECT custom_enabled, custom_position FROM plan_category_sales")).one()
            self.assertEqual(tuple(row), (False, "bottom"))
            with Operations.context(MigrationContext.configure(conn)):
                module.downgrade()
            self.assertFalse(sa.inspect(conn).has_table("plan_category_sales"))
            self.assertEqual(conn.execute(sa.text("SELECT count(*) FROM plan_categories")).scalar(), 1)


if __name__ == "__main__":
    unittest.main()
