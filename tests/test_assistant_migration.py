"""The assistant's tables: safe to add twice, equal to the models, and removed without touching other tables."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext

from app.db.models import AssistantMessage, AssistantModel, AssistantUsage
from tests.postgres_support import scoped_sync_engine

MIGRATION = Path(__file__).resolve().parent.parent / "alembic" / "versions" / "0197_assistant.py"
TABLES = [model.__table__ for model in (AssistantModel, AssistantMessage, AssistantUsage)]


class MigrationTests(unittest.TestCase):
    def test_the_tables_are_added_twice_and_dropped_twice(self) -> None:
        spec = importlib.util.spec_from_file_location("assistant_migration", MIGRATION)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE bot_users (id integer PRIMARY KEY)"))
            conn.execute(sa.text("INSERT INTO bot_users VALUES (1)"))
            with Operations.context(MigrationContext.configure(conn)):
                module.upgrade()
                module.upgrade()
                inspector = sa.inspect(conn)
                for table in TABLES:
                    with self.subTest(table=table.name):
                        self.assertEqual({c["name"] for c in inspector.get_columns(table.name)}, {c.name for c in table.columns})
                        self.assertEqual({i["name"] for i in inspector.get_indexes(table.name)}, {i.name for i in table.indexes})
                insert = "INSERT INTO assistant_models (provider, base_url, model_name, api_key_encrypted, role) VALUES ('c','u','m','k','main')"
                conn.execute(sa.text(insert))
                with self.assertRaises(sa.exc.IntegrityError), conn.begin_nested():
                    conn.execute(sa.text(insert))
                module.downgrade()
                module.downgrade()
            self.assertFalse(sa.inspect(conn).has_table("assistant_models"))
            self.assertEqual(conn.scalar(sa.text("SELECT count(*) FROM bot_users")), 1)
