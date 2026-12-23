"""The assistant's tables: safe to add twice, equal to the models, and removed without touching other tables."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from types import ModuleType

import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext

from app.db.models import AssistantAction, AssistantMessage, AssistantModel, AssistantUsage
from tests.postgres_support import scoped_sync_engine

VERSIONS = Path(__file__).resolve().parent.parent / "alembic" / "versions"
MODELS_INSERT = "INSERT INTO assistant_models (provider, base_url, model_name, api_key_encrypted, role) VALUES ('c','u','m','k','main')"


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, VERSIONS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = scoped_sync_engine()
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE bot_users (id integer PRIMARY KEY)"))
            conn.execute(sa.text("INSERT INTO bot_users VALUES (1)"))

    def assert_like_the_model(self, conn: sa.Connection, table: sa.Table) -> None:
        inspector = sa.inspect(conn)
        self.assertEqual({c["name"] for c in inspector.get_columns(table.name)}, {c.name for c in table.columns})
        self.assertEqual({i["name"] for i in inspector.get_indexes(table.name)}, {i.name for i in table.indexes})

    def test_the_tables_are_added_twice_and_dropped_twice(self) -> None:
        module = load("0198_assistant")
        with self.engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
            module.upgrade()
            for model in (AssistantModel, AssistantMessage, AssistantUsage):
                with self.subTest(table=model.__tablename__):
                    self.assert_like_the_model(conn, model.__table__)
            conn.execute(sa.text(MODELS_INSERT))
            with self.assertRaises(sa.exc.IntegrityError), conn.begin_nested():
                conn.execute(sa.text(MODELS_INSERT))
            module.downgrade()
            module.downgrade()
            self.assertFalse(sa.inspect(conn).has_table("assistant_models"))
            self.assertEqual(conn.scalar(sa.text("SELECT count(*) FROM bot_users")), 1)

    def test_prepared_changes_come_and_go_without_the_other_tables(self) -> None:
        before, module = load("0198_assistant"), load("0199_assistant_actions")
        with self.engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            before.upgrade()
            conn.execute(sa.text(MODELS_INSERT))
            module.upgrade()
            module.upgrade()
            self.assert_like_the_model(conn, AssistantAction.__table__)
            module.downgrade()
            module.downgrade()
            self.assertFalse(sa.inspect(conn).has_table("assistant_actions"))
            self.assertEqual(conn.scalar(sa.text("SELECT count(*) FROM assistant_models")), 1)
