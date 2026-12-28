"""The home page's shortcuts: each person's own choice, only what they may open, and at most eight."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext

from app.db.models import PanelHomeShortcuts
from app.services.home_shortcuts import (
    DEFAULT_KEYS,
    MAX_SHORTCUTS,
    Shortcut,
    arrange,
    available_shortcuts,
    load_home_shortcuts,
    save_home_shortcuts,
)
from app.services.resellers import DEFAULT_FEATURE_PERMS
from tests.postgres_support import PostgresTestCase, scoped_sync_engine
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

OWNER = {"role": "admin", "org_principal_id": 1, "org_depth": 0, "org_parent_id": None, "org_status": "active", "permissions": []}
MIGRATION = Path(__file__).resolve().parent.parent / "alembic" / "versions" / "0201_home_shortcuts.py"


def shop(user_id: int, *permissions: str) -> dict:
    return {"role": "reseller", "bot_user_id": user_id, "permissions": list(permissions)}


def keys(shortcuts: tuple[Shortcut, ...]) -> tuple[str, ...]:
    return tuple(shortcut.key for shortcut in shortcuts)


class ChoiceTests(PostgresTestCase):
    async def save(self, staff: dict, *chosen: str) -> None:
        async with self.Session() as session:
            await save_home_shortcuts(session, staff, chosen)

    async def chosen(self, staff: dict) -> tuple[str, ...]:
        async with self.Session() as session:
            return keys((await load_home_shortcuts(session, staff)).chosen)

    async def test_the_first_visit_shows_the_same_four_as_before(self) -> None:
        self.assertEqual(await self.chosen(OWNER), DEFAULT_KEYS)

    async def test_a_choice_keeps_its_order_and_belongs_to_one_person(self) -> None:
        first, second = shop(5, "dashboard", "orders", "payments"), shop(6, "dashboard", "orders", "payments")
        before = await self.chosen(second)
        await self.save(first, "orders", "receipts")
        await self.save(first, "receipts", "orders")
        self.assertEqual(await self.chosen(first), ("receipts", "orders"))
        self.assertEqual(await self.chosen(second), before)

    async def test_turning_everything_off_stays_off(self) -> None:
        await self.save(OWNER)
        self.assertEqual(await self.chosen(OWNER), ())

    async def test_a_permission_that_was_taken_away_hides_the_tile_and_returns_it_later(self) -> None:
        await self.save(shop(5, "orders", "payments"), "receipts", "orders")
        self.assertEqual(await self.chosen(shop(5, "orders")), ("orders",))
        self.assertEqual(await self.chosen(shop(5, "orders", "payments")), ("receipts", "orders"))

    async def test_a_page_the_person_may_not_open_is_refused(self) -> None:
        for wanted in ("backup", "receipts", "no-such-page"):
            with self.subTest(wanted), self.assertRaises(ValueError):
                await self.save(shop(5, "orders"), "orders", wanted)

    async def test_more_than_eight_are_refused_and_nothing_changes(self) -> None:
        everything = keys(available_shortcuts(OWNER))
        self.assertGreater(len(everything), MAX_SHORTCUTS)
        await self.save(OWNER, *everything[:MAX_SHORTCUTS])
        with self.assertRaises(ValueError):
            await self.save(OWNER, *everything[: MAX_SHORTCUTS + 1])
        self.assertEqual(await self.chosen(OWNER), everything[:MAX_SHORTCUTS])


class OfferTests(unittest.TestCase):
    def test_the_owner_is_offered_the_server_and_a_shop_its_subscriptions(self) -> None:
        owner = {s.key: s.label for s in available_shortcuts({**OWNER, "pg_permissions": ["pg_overview", "pg_users", "pg_nodes"]})}
        self.assertEqual((owner["pg_overview"], owner["pg_users"], owner["pg_nodes"]), ("پاسارگارد", "کاربران پاسارگارد", "نودها"))
        seller = {**shop(5, "dashboard"), "pg_permissions": ["pg_users"], "pg_user_actions": {"create": True}}
        self.assertLessEqual({"pg_users", "pg_user_new"}, set(keys(available_shortcuts(seller))))
        self.assertIn("اشتراک‌ها", [s.label for s in available_shortcuts(seller)])
        self.assertNotIn("pg_user_new", keys(available_shortcuts({**seller, "pg_user_actions": {"read": True}})))

    def test_a_page_outside_the_persons_rights_is_not_offered(self) -> None:
        offered = set(keys(available_shortcuts(shop(5, "tickets"))))
        self.assertFalse(offered & {"pg_overview", "pg_nodes", "pg_users", "pg_user_new", "resellers", "update", "backup",
                                    "bot_settings", "payment_settings", "campaigns"})


class ColumnTests(unittest.TestCase):
    def test_no_row_has_more_than_four_or_is_left_with_one_tile(self) -> None:
        available = available_shortcuts(OWNER)
        for count in range(1, MAX_SHORTCUTS + 1):
            shown = arrange(available, keys(available)[:count])
            with self.subTest(count):
                self.assertEqual(len(shown.chosen), count)
                self.assertLessEqual(shown.columns, 4)
                self.assertFalse(count > 1 and count % shown.columns == 1)


class RouteTests(RoutesHarness):
    async def save(self, session: dict, *chosen: str, token: str = "token"):
        return await self.call(
            session, "POST", "/home/shortcuts", data={"csrf_token": token, "shortcut": list(chosen)}, headers={"x-csrf-token": token}
        )

    async def test_a_save_answers_with_the_new_tiles_and_the_page_keeps_them(self) -> None:
        saved = await self.save(OWNER_SESSION, "backup", "sale")
        self.assertEqual(saved.status_code, 200)
        self.assertLess(saved.text.index("/settings?tab=backup"), saved.text.index("/deposits/new"))
        self.assertNotIn("/broadcast#modal-bc-new", saved.text)
        self.assertIn(saved.text.strip(), (await self.call(OWNER_SESSION, "GET", "/home/body")).text)

    async def test_with_everything_off_the_edit_button_is_still_there(self) -> None:
        saved = await self.save(OWNER_SESSION)
        self.assertNotIn("home-create-item", saved.text)
        self.assertIn('data-modal-open="modal-home-shortcuts"', saved.text)

    async def test_the_owners_pages_are_refused_to_a_shop(self) -> None:
        refused = await self.save(SHOP_SESSION, "backup")
        self.assertEqual(refused.status_code, 400)
        self.assertIn("میان‌بر", refused.text)

    async def test_a_forged_request_and_a_visitor_change_nothing(self) -> None:
        self.assertEqual((await self.save(OWNER_SESSION, "backup", token="forged")).status_code, 403)
        visitor = await self.client.post("/home/shortcuts", data={"shortcut": "backup"})
        self.assertNotEqual(visitor.status_code, 200)
        self.assertNotIn("/settings?tab=backup\"><span class=\"tile", (await self.call(OWNER_SESSION, "GET", "/home/body")).text)

    async def test_every_shortcut_opens_a_page_that_has_the_window_it_names(self) -> None:
        for session in (OWNER_SESSION, SHOP_SESSION):
            page = (await self.call(session, "GET", "/home")).text
            staff = OWNER if session is OWNER_SESSION else shop(5, *DEFAULT_FEATURE_PERMS.split(","))
            offered = [s for s in available_shortcuts(staff) if f'value="{s.key}"' in page]
            self.assertTrue(offered)
            for shortcut in offered:
                path, _, window = shortcut.href.partition("#")
                with self.subTest(role=session["role"], key=shortcut.key):
                    answer = await self.call(session, "GET", path)
                    self.assertEqual(answer.status_code, 200)
                    self.assertIn(f'id="{window}"' if window else "<h1", answer.text)


class MigrationTests(unittest.TestCase):
    def test_the_table_is_added_twice_and_dropped_twice(self) -> None:
        spec = importlib.util.spec_from_file_location("home_shortcuts_migration", MIGRATION)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        table = PanelHomeShortcuts.__table__
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
            module.upgrade()
            self.assertEqual({c["name"] for c in sa.inspect(conn).get_columns(table.name)}, {c.name for c in table.columns})
            module.downgrade()
            module.downgrade()
            self.assertFalse(sa.inspect(conn).has_table(table.name))


if __name__ == "__main__":
    unittest.main()
