"""A category description of several lines: stored as written, bounded, scoped to its shop, and migrated safely."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.db.models import PlanCategory
from app.services.plan_categories import CATEGORY_DESCRIPTION_LIMIT, create_category, update_category
from app.services.shop_scope import ShopScopeError
from tests.postgres_support import PostgresTestCase, add_shop_users, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
ADMIN = {"role": "admin", "org_depth": 0, "org_principal_id": 1, "org_status": "active"}
SHOP, OTHER_SHOP = 501, 502


def shop_staff(shop_id: int) -> dict:
    return {"role": "reseller", "bot_user_id": shop_id}


class LongDescriptionTests(PostgresTestCase):
    async def test_line_breaks_of_the_browser_are_kept_as_single_characters(self) -> None:
        async with self.Session() as session:
            made = await create_category(session, ADMIN, name="VIP", description="  یک\r\n\r\n• دو\r\n")
            self.assertEqual(made.description, "یک\n\n• دو")

    async def test_the_limit_counts_a_line_break_once(self) -> None:
        full = "\r\n".join(["x" * 9] * (CATEGORY_DESCRIPTION_LIMIT // 10)) + "x"
        async with self.Session() as session:
            made = await create_category(session, ADMIN, name="VIP", description=full)
            category_id = made.id
            await session.commit()
            with self.assertRaisesRegex(ValueError, "حداکثر"):
                await update_category(session, ADMIN, category_id, description=full + "x")
        async with self.Session() as session:
            stored = await session.get(PlanCategory, category_id)
            self.assertEqual(len(stored.description), CATEGORY_DESCRIPTION_LIMIT)

    async def test_an_empty_description_is_cleared(self) -> None:
        async with self.Session() as session:
            made = await create_category(session, ADMIN, name="VIP", description="متن")
            await update_category(session, ADMIN, made.id, description=" \r\n ")
            self.assertIsNone(made.description)

    async def test_another_shop_cannot_change_it(self) -> None:
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        async with self.Session() as session:
            made = await create_category(session, shop_staff(SHOP), name="VIP", description="متن")
            with self.assertRaises((ShopScopeError, ValueError)):
                await update_category(session, shop_staff(OTHER_SHOP), made.id, description="hack")
            self.assertEqual(made.description, "متن")


class CategoryWindowTests(unittest.TestCase):
    def test_the_window_accepts_as_much_as_the_service(self) -> None:
        from app.api.app import templates

        html = templates.env.get_template("_plan_category_modal.html").render(category_style_options=[])
        area = html.split("<textarea", 1)[1].split(">", 1)[0]
        self.assertIn('name="description"', area)
        self.assertIn(f'maxlength="{CATEGORY_DESCRIPTION_LIMIT}"', area)


class LongDescriptionMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade_keep_the_rows(self) -> None:
        spec = importlib.util.spec_from_file_location("long_category_text", ROOT / "alembic/versions/0220_long_category_text.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            conn.execute(sa.text("CREATE TABLE plan_categories (id INTEGER PRIMARY KEY, description VARCHAR(255))"))
            conn.execute(sa.text("INSERT INTO plan_categories VALUES (1, 'old'), (2, NULL)"))
            migration.upgrade()
            migration.upgrade()
            conn.execute(sa.text("INSERT INTO plan_categories VALUES (3, repeat('x', 1000))"))
            migration.downgrade()
            migration.downgrade()
            rows = conn.execute(sa.text("SELECT id, description FROM plan_categories ORDER BY id")).all()
        self.assertEqual([tuple(row) for row in rows], [(1, "old"), (2, None), (3, "x" * 255)])


if __name__ == "__main__":
    unittest.main()
