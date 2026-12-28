"""Discount codes limited to plan categories: rules, shop scope, page, routes and migration."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select

from app.db.models import ChargeCode, Plan, PlanCategory
from app.services.gift_codes import MAX_CODE_CATEGORIES, describe_code, validate_rules
from app.services.orders import apply_discount, apply_discount_to_order
from tests.postgres_support import scoped_sync_engine
from tests.test_gift_code_page import _reseller
from tests import test_gift_code_plan_limit as plan_limit
from tests.test_gift_code_plan_limit import OTHER_SHOP, PLAN_50, PLAN_100, PLAN_OTHER, SHOP

CATEGORY, SECOND, FOREIGN, WHOLESALE = 70, 71, 72, 73
ROOT = Path(__file__).resolve().parents[1]


class CategoryLimitedCodeTests(unittest.IsolatedAsyncioTestCase):
    order = plan_limit.PlanLimitedCodeTests.order
    code = plan_limit.PlanLimitedCodeTests.code
    asyncTearDown = plan_limit.PlanLimitedCodeTests.asyncTearDown

    async def asyncSetUp(self) -> None:
        await plan_limit.PlanLimitedCodeTests.asyncSetUp(self)
        async with self.Session() as session:
            session.add_all([
                PlanCategory(id=CATEGORY, name="حجمی", owner_reseller_id=SHOP),
                PlanCategory(id=SECOND, name="نامحدود", owner_reseller_id=SHOP),
                PlanCategory(id=FOREIGN, name="دیگری", owner_reseller_id=OTHER_SHOP),
                PlanCategory(id=WHOLESALE, name="همکار", owner_reseller_id=SHOP, audience="resellers"),
            ])
            await session.flush()
            (await session.get(Plan, PLAN_50)).category_id = CATEGORY
            (await session.get(Plan, PLAN_100)).category_id = SECOND
            await session.commit()

    async def discount(self, session, plan_id: int, key: str) -> int:
        return (await apply_discount_to_order(session, await self.order(session, plan_id=plan_id), key)).discount_amount

    async def test_only_plans_of_the_category_get_the_discount(self) -> None:
        async with self.Session() as session:
            key = (await self.code(session, category_ids=[str(CATEGORY)])).code
            self.assertEqual(await self.discount(session, PLAN_50, key), 20_000)
            for plan_id in (PLAN_100, PLAN_OTHER):
                with self.subTest(plan_id=plan_id), self.assertRaisesRegex(ValueError, "پلن"):
                    await self.discount(session, plan_id, key)
                await session.commit()

    async def test_a_plan_moved_into_the_category_later_fits(self) -> None:
        async with self.Session() as session:
            key = (await self.code(session, category_ids=[str(CATEGORY)])).code
            (await session.get(Plan, PLAN_OTHER)).category_id = CATEGORY
            await session.commit()
            self.assertEqual(await self.discount(session, PLAN_OTHER, key), 20_000)

    async def test_a_category_and_a_plan_together_cover_both(self) -> None:
        async with self.Session() as session:
            key = (await self.code(session, category_ids=[str(CATEGORY)], plan_ids=[str(PLAN_OTHER)])).code
            for plan_id in (PLAN_50, PLAN_OTHER):
                self.assertEqual(await self.discount(session, plan_id, key), 20_000)
            with self.assertRaises(ValueError):
                await self.discount(session, PLAN_100, key)

    async def test_a_preview_without_an_order_promises_nothing(self) -> None:
        async with self.Session() as session:
            code = await self.code(session, category_ids=[str(CATEGORY)])
            self.assertEqual(await apply_discount(session, code.code, 100_000), (0, None))

    async def test_only_the_shops_own_customer_categories_can_be_chosen(self) -> None:
        async with self.Session() as session:
            for category_id in (FOREIGN, WHOLESALE, 999):
                with self.subTest(category_id=category_id), self.assertRaisesRegex(ValueError, "فروشگاه"):
                    await self.code(session, category_ids=[str(CATEGORY), str(category_id)])

    async def test_the_list_names_categories_then_plans(self) -> None:
        async with self.Session() as session:
            code = await self.code(session, category_ids=[str(CATEGORY)], plan_ids=[str(PLAN_OTHER)])
        self.assertEqual(describe_code(code, {PLAN_OTHER: "10 گیگ"}, {CATEGORY: "حجمی"})["plans_label"], "حجمی، 10 گیگ")
        self.assertEqual(describe_code(code, {PLAN_OTHER: "10 گیگ"}, {})["plans_label"], "دستهٔ حذف‌شده، 10 گیگ")

    async def test_invalid_category_limits_are_refused(self) -> None:
        for rules in (
            dict(kind="wallet", amount=100, category_ids=["10"]),
            dict(kind="discount", percent=20, category_ids=["abc"]),
            dict(kind="discount", percent=20, category_ids=[True]),
            dict(kind="discount", percent=20, category_ids=[str(2**31)]),
            dict(kind="discount", percent=20, category_ids=[str(i) for i in range(1, MAX_CODE_CATEGORIES + 2)]),
        ):
            with self.subTest(rules=rules), self.assertRaises(ValueError):
                validate_rules(**rules)


class CategoryLimitPageTests(plan_limit.PlanLimitPageTests):
    """The same page and routes with categories; the inherited plan checks run beside them."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            session.add_all([
                PlanCategory(id=CATEGORY, name="دستهٔ <i>پنج</i>", owner_reseller_id=5),
                PlanCategory(id=FOREIGN, name="دستهٔ شش", owner_reseller_id=6),
            ])
            await session.commit()

    async def test_the_form_offers_the_shops_own_categories_only(self) -> None:
        page = (await self._get(_reseller(["gift_codes"], shop_id=5))).text
        self.assertIn(f'name="category_ids" value="{CATEGORY}"', page)
        self.assertIn("&lt;i&gt;پنج&lt;/i&gt;", page)
        self.assertNotIn("دستهٔ شش", page)

    async def test_create_and_edit_keep_categories_within_the_shop(self) -> None:
        base = {"kind": "discount", "percent": "20"}
        created = await self.post("/plans/gift-codes", {**base, "code": "CAT20", "category_ids": [str(CATEGORY)]})
        self.assertIn("ok=", created.headers["location"])
        async with self.Session() as session:
            code = await session.scalar(select(ChargeCode).where(ChargeCode.code == "CAT20"))
        self.assertEqual(code.category_ids, str(CATEGORY))
        refused = await self.post(f"/plans/gift-codes/{code.id}/edit", {**base, "category_ids": [str(FOREIGN)]})
        self.assertIn("err=", refused.headers["location"])
        cleared = await self.post(f"/plans/gift-codes/{code.id}/edit", base)
        self.assertIn("ok=", cleared.headers["location"])
        async with self.Session() as session:
            self.assertIsNone((await session.get(ChargeCode, code.id)).category_ids)


class CategoryMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade_keep_existing_rows(self) -> None:
        path = ROOT / "alembic/versions/0200_code_categories_reservation_discount.py"
        spec = importlib.util.spec_from_file_location("code_categories_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE charge_codes (id INTEGER PRIMARY KEY, code VARCHAR(64))"))
            conn.execute(sa.text("CREATE TABLE service_reservations (id INTEGER PRIMARY KEY, amount INTEGER)"))
            conn.execute(sa.text("INSERT INTO charge_codes VALUES (1, 'KEEP')"))
            conn.execute(sa.text("INSERT INTO service_reservations VALUES (1, 300)"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                self.assertIsNone(conn.execute(sa.text("SELECT category_ids FROM charge_codes")).scalar())
                self.assertEqual(
                    conn.execute(sa.text("SELECT discount_code, discount_amount FROM service_reservations")).one(), (None, 0)
                )
                migration.downgrade()
                migration.downgrade()
                names = {column["name"] for column in sa.inspect(conn).get_columns("service_reservations")}
                self.assertEqual(names, {"id", "amount"})
                self.assertEqual(conn.execute(sa.text("SELECT code FROM charge_codes")).scalar(), "KEEP")
                migration.upgrade()
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
