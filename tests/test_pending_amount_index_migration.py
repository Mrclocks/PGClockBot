"""The index of pending payments by amount: built once without blocking, rebuilt when interrupted, removed again."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from tests.postgres_support import scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]


def load_migration():
    spec = importlib.util.spec_from_file_location("pending_amount", ROOT / "alembic/versions/0205_pending_amount_index.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PendingAmountIndexMigrationTests(unittest.TestCase):
    """Runs the migration the way Alembic does: inside a migration transaction, on a filled table."""

    def setUp(self) -> None:
        self.migration = load_migration()
        self.engine = scoped_sync_engine()
        with self.engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE payments (id SERIAL PRIMARY KEY, amount INTEGER, status TEXT, created_at TIMESTAMPTZ)"))
            conn.execute(sa.text(
                "INSERT INTO payments (amount, status, created_at) "
                "SELECT g % 7, 'pending', now() - g * interval '1 hour' FROM generate_series(1, 500) g"
            ))

    def tearDown(self) -> None:
        self.engine.dispose()

    def run_step(self, *, down: bool = False) -> None:
        with self.engine.connect() as conn:
            context = MigrationContext.configure(conn)
            with Operations.context(context), context.begin_transaction():
                (self.migration.downgrade if down else self.migration.upgrade)()

    def index_state(self) -> bool | None:
        """``True`` valid, ``False`` invalid, ``None`` missing."""
        with self.engine.connect() as conn:
            row = conn.execute(sa.text(
                "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relname = 'ix_payments_pending_amount' AND n.nspname = 'public'"
            )).first()
        return None if row is None else bool(row[0])

    def test_a_database_without_the_table_is_left_alone(self) -> None:
        with self.engine.begin() as conn:
            conn.execute(sa.text("DROP TABLE payments"))
        self.run_step()
        self.run_step(down=True)
        self.assertIsNone(self.index_state())

    def test_concurrent_build_is_idempotent_and_downgrades(self) -> None:
        self.run_step()
        self.run_step()
        self.assertIs(self.index_state(), True)
        self.run_step(down=True)
        self.assertIsNone(self.index_state())
        self.run_step(down=True)
        self.run_step()
        self.assertIs(self.index_state(), True)

    def test_an_interrupted_build_is_rebuilt(self) -> None:
        with self.engine.begin() as conn:
            conn.execute(sa.text("CREATE INDEX ix_payments_pending_amount ON payments (amount)"))
            conn.execute(sa.text(
                "UPDATE pg_index SET indisvalid = false WHERE indexrelid = 'ix_payments_pending_amount'::regclass"
            ))
        self.assertIs(self.index_state(), False)
        self.run_step()
        self.assertIs(self.index_state(), True)

    def test_the_index_is_built_and_dropped_concurrently(self) -> None:
        # CONCURRENTLY only works outside a transaction, so seeing it run proves the bot can keep
        # writing payments while a large table is indexed.
        statements: list[str] = []
        sa.event.listen(self.engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
        self.run_step()
        self.run_step(down=True)
        index_ddl = [sql for sql in statements if "ix_payments_pending_amount" in sql and sql.lstrip().upper().startswith(("CREATE", "DROP"))]
        self.assertEqual(len(index_ddl), 2, index_ddl)
        self.assertTrue(all("CONCURRENTLY" in sql for sql in index_ddl), index_ddl)
