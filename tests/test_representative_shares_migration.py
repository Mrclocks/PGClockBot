"""Migration 0191 keeps rows, runs twice, and leaves every existing representative as it was."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text

from tests.postgres_support import scoped_sync_engine

SEED = """
CREATE TABLE reseller_profiles (id integer primary key);
CREATE TABLE reseller_plans (id integer primary key);
INSERT INTO reseller_plans VALUES (1);
CREATE TABLE pg_admin_subscriptions (id integer primary key);
CREATE TABLE org_principals (id integer primary key, parent_id integer, depth integer, reseller_profile_id integer);
INSERT INTO reseller_profiles VALUES (1), (2), (3);
INSERT INTO pg_admin_subscriptions VALUES (1);
INSERT INTO org_principals VALUES (1, NULL, 0, NULL), (2, 1, 1, 1), (3, 1, 1, 2), (4, 2, 2, 3);
"""


class RepresentativeSharesMigrationTests(unittest.TestCase):
    def test_upgrade_runs_twice_and_downgrade_keeps_rows(self) -> None:
        path = Path(__file__).resolve().parents[1] / "alembic/versions/0191_representative_shares.py"
        spec = importlib.util.spec_from_file_location("representative_shares_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        try:
            with engine.begin() as conn:
                conn.execute(text(SEED))
                with Operations.context(MigrationContext.configure(conn)):
                    migration.upgrade()
                    conn.execute(text("UPDATE reseller_profiles SET can_create_children = false WHERE id = 1"))
                    migration.upgrade()
                    rows = conn.execute(text("SELECT id FROM reseller_profiles WHERE can_create_children")).scalars().all()
                    self.assertEqual(rows, [], "a second run must not undo the owner's choice")
                    migration.downgrade()
                    migration.downgrade()
                    self.assertEqual([c["name"] for c in inspect(conn).get_columns("pg_admin_subscriptions")], ["id"])
                    migration.upgrade()
                    rows = conn.execute(text("SELECT id FROM reseller_profiles WHERE can_create_children")).scalars().all()
                    self.assertEqual(rows, [1])
                    rows = conn.execute(text(
                        "SELECT id FROM reseller_profiles WHERE shares_parent_package OR panel_login_paused"
                    )).scalars().all()
                    self.assertEqual(rows, [], "existing sub-representatives keep working as they did")
                    for table, count in (("reseller_profiles", 3), ("reseller_plans", 1)):
                        opened = conn.execute(text(f"SELECT count(*) FROM {table} WHERE pg_login_allowed")).scalar_one()
                        self.assertEqual(opened, count, table)
                    undecided = text("SELECT id FROM reseller_profiles WHERE can_create_children IS NULL ORDER BY id")
                    self.assertEqual(conn.execute(undecided).scalars().all(), [2, 3])
                    conn.execute(text("INSERT INTO reseller_profiles (id) VALUES (4)"))
                    self.assertEqual(conn.execute(undecided).scalars().all(), [2, 3], "a new one starts off")
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
