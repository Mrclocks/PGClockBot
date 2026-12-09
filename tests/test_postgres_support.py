"""The shared PostgreSQL test helpers isolate tests and clean up after them."""

from __future__ import annotations

import asyncio
import os
import secrets
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from sqlalchemy import func, make_url, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.db.models import BotUser, ChargeCode, Plan, PlanCategory, Setting
from tests import postgres_support
from tests.postgres_support import (
    GENERATED_ID_START,
    TEST_DATABASE_URL_ENV,
    MissingTestDatabaseError,
    PostgresTestCase,
    _quoted,
    add_rows,
    add_shop_users,
    isolated_database,
    postgres_test_url,
    scoped_async_engine,
    scoped_database_url,
    scoped_sync_engine,
)


async def _scalar(url: str, statement: str, **params: object) -> object:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            return (await conn.execute(text(statement), params)).scalar()
    finally:
        await engine.dispose()


async def _database_exists(url: str) -> bool:
    name = make_url(url).database
    count = await _scalar(postgres_test_url(), "SELECT count(*) FROM pg_database WHERE datname = :name", name=name)
    return count == 1


async def _table_count(url: str) -> object:
    return await _scalar(url, "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")


class TestDatabaseUrlTests(unittest.TestCase):
    def test_missing_url_fails_instead_of_skipping(self) -> None:
        with patch.dict(os.environ, {TEST_DATABASE_URL_ENV: ""}):
            with self.assertRaises(MissingTestDatabaseError):
                postgres_test_url()

    def test_non_postgres_url_is_rejected(self) -> None:
        with patch.dict(os.environ, {TEST_DATABASE_URL_ENV: "mysql://user:pw@localhost/db"}):
            with self.assertRaises(MissingTestDatabaseError):
                postgres_test_url()

    def test_plain_postgres_url_gets_the_async_driver(self) -> None:
        with patch.dict(os.environ, {TEST_DATABASE_URL_ENV: "postgresql://user:pw@localhost:5432/db"}):
            self.assertEqual(postgres_test_url(), "postgresql+asyncpg://user:pw@localhost:5432/db")

    def test_only_generated_names_are_interpolated(self) -> None:
        for hostile in ("public", 'pgct_db_x"; DROP DATABASE postgres; --', "pgct_db_a b"):
            with self.assertRaises(ValueError):
                _quoted(hostile)

    def test_app_engine_points_at_the_test_server(self) -> None:
        self.assertEqual(make_url(os.environ["DATABASE_URL"]).host, make_url(postgres_test_url()).host)


class IsolatedDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_databases_do_not_see_each_others_rows(self) -> None:
        async with isolated_database(create_tables=True) as first, isolated_database(create_tables=True) as second:
            async with first.Session() as session:
                session.add(Setting(key="only_in_first", value="1"))
                await session.commit()
            async with second.Session() as session:
                self.assertEqual(await session.scalar(select(func.count()).select_from(Setting)), 0)

    async def test_rows_of_a_failed_test_body_do_not_reach_the_next_database(self) -> None:
        with self.assertRaises(RuntimeError):
            async with isolated_database(create_tables=True) as database:
                async with database.Session() as session:
                    session.add(Setting(key="left_behind", value="1"))
                    await session.commit()
                raise RuntimeError("test body failed")
        async with isolated_database(create_tables=True) as database:
            self.assertEqual(await _scalar(database.url, "SELECT count(*) FROM settings"), 0)

    async def test_database_starts_empty_unless_tables_are_requested(self) -> None:
        async with isolated_database() as empty, isolated_database(create_tables=True) as full:
            self.assertEqual(await _table_count(empty.url), 0)
            self.assertEqual(await _scalar(full.url, "SELECT count(*) FROM settings"), 0)

    async def test_concurrent_sessions_see_each_others_commits(self) -> None:
        async with isolated_database(create_tables=True) as database:
            async def write(key: str) -> None:
                async with database.Session() as session:
                    session.add(Setting(key=key, value="1"))
                    await session.commit()

            await asyncio.gather(*(write(f"key_{index}") for index in range(5)))
            async with database.Session() as session:
                self.assertEqual(await session.scalar(select(func.count()).select_from(Setting)), 5)


class ScopedDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_calls_in_one_test_share_the_database(self) -> None:
        first = scoped_async_engine()
        second = scoped_async_engine()
        try:
            async with first.begin() as conn:
                await conn.execute(text("INSERT INTO settings (key, value) VALUES ('shared', '1')"))
            async with second.connect() as conn:
                self.assertEqual(await conn.scalar(text("SELECT value FROM settings WHERE key = 'shared'")), "1")
        finally:
            await first.dispose()
            await second.dispose()

    async def test_a_different_key_gives_a_separate_database(self) -> None:
        self.assertNotEqual(scoped_database_url(), scoped_database_url(key="second"))
        self.assertEqual(scoped_database_url(key="second"), scoped_database_url(key="second"))

    async def test_generated_ids_do_not_collide_with_seeded_ones(self) -> None:
        engine = scoped_async_engine()
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with sessions() as session:
                session.add(Setting(id=1, key="seeded", value="1"))
                await session.commit()
                generated = Setting(key="generated", value="1")
                session.add(generated)
                await session.commit()
            self.assertEqual(generated.id, GENERATED_ID_START)
        finally:
            await engine.dispose()

    async def test_shop_users_satisfy_shop_foreign_keys(self) -> None:
        engine = scoped_async_engine()
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            await add_shop_users(sessions, 41, 42)
            async with sessions() as session:
                session.add(ChargeCode(code="SHOP41", amount=1, reseller_id=41))
                await session.commit()
                roles = (await session.scalars(select(BotUser.role).where(BotUser.id.in_([41, 42])))).all()
            self.assertEqual(roles, ["reseller", "reseller"])
        finally:
            await engine.dispose()

    async def test_add_rows_orders_seed_rows_by_their_foreign_keys(self) -> None:
        engine = scoped_async_engine()
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with sessions() as session:
                # Children listed before their parents, across tables and within bot_users.
                await add_rows(session, [
                    Plan(id=7, name="plan", price=1, category_id=3, owner_reseller_id=5),
                    BotUser(id=6, telegram_id=106, referral_code="customer", reseller_id=5),
                    PlanCategory(id=3, name="category", audience="users", owner_reseller_id=5),
                    BotUser(id=5, telegram_id=105, referral_code="shop", role="reseller"),
                ])
                await session.commit()
                self.assertEqual(await session.scalar(select(Plan.category_id).where(Plan.id == 7)), 3)
        finally:
            await engine.dispose()

    def test_sync_engine_starts_empty_for_migration_tests(self) -> None:
        engine = scoped_sync_engine()
        try:
            with engine.connect() as conn:
                tables = conn.scalar(
                    text("SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")
                )
        finally:
            engine.dispose()
        self.assertEqual(tables, 0)

    async def test_scope_end_closes_open_connections(self) -> None:
        scope = postgres_support.begin_scope()
        url = scoped_database_url()
        engine = create_async_engine(url, poolclass=NullPool)
        conn = await engine.connect()
        try:
            await asyncio.to_thread(postgres_support.end_scope, scope)
            name = make_url(url).database
            others = await _scalar(
                postgres_test_url(), "SELECT count(*) FROM pg_stat_activity WHERE datname = :name", name=name
            )
            self.assertEqual(others, 0)
        finally:
            await conn.invalidate()
            await engine.dispose()


class DatabaseReuseTests(unittest.IsolatedAsyncioTestCase):
    """A finished test's database is reused only when it is as good as a fresh clone."""

    async def _finish_scope(self, scope: postgres_support.DatabaseScope) -> None:
        await asyncio.to_thread(postgres_support.end_scope, scope)

    async def _run_in_scope(self, statements: list[str], *, tables: bool = True) -> str:
        scope = postgres_support.begin_scope()
        url = scoped_database_url(tables=tables)
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                for statement in statements:
                    await conn.execute(text(statement))
        finally:
            await engine.dispose()
            await self._finish_scope(scope)
        return url

    async def test_a_reused_database_has_no_rows_and_fresh_ids(self) -> None:
        used = await self._run_in_scope([
            "INSERT INTO settings (key, value) VALUES ('first_test', '1')",
            "INSERT INTO settings (key, value) VALUES ('second_row', '1')",
        ])
        scope = postgres_support.begin_scope()
        try:
            url = scoped_database_url()
            self.assertEqual(url, used)
            self.assertEqual(await _scalar(url, "SELECT count(*) FROM settings"), 0)
            new_id = await _scalar(url, "INSERT INTO settings (key, value) VALUES ('next', '1') RETURNING id")
            self.assertEqual(new_id, GENERATED_ID_START)
        finally:
            await self._finish_scope(scope)

    async def test_rows_linked_by_foreign_keys_are_all_removed(self) -> None:
        scope = postgres_support.begin_scope()
        used = scoped_database_url()
        engine = scoped_async_engine(poolclass=NullPool)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with sessions() as session:
                # The customer references its shop in the same table; the charge code references the shop.
                await add_rows(session, [
                    BotUser(id=6, telegram_id=106, referral_code="customer", reseller_id=5),
                    ChargeCode(code="SHOP5", amount=1, reseller_id=5),
                    BotUser(id=5, telegram_id=105, referral_code="shop", role="reseller"),
                ])
                await session.commit()
        finally:
            await engine.dispose()
            await self._finish_scope(scope)
        scope = postgres_support.begin_scope()
        try:
            url = scoped_database_url()
            self.assertEqual(url, used)
            for table in ("bot_users", "charge_codes"):
                self.assertEqual(await _scalar(url, f"SELECT count(*) FROM {table}"), 0)
        finally:
            await self._finish_scope(scope)

    async def test_a_database_with_a_changed_schema_is_dropped(self) -> None:
        for change in (
            "ALTER TABLE settings ADD COLUMN extra integer",
            "CREATE TABLE extra_table (id integer)",
            "CREATE INDEX extra_index ON settings (value)",
            "ALTER TABLE settings ALTER COLUMN value DROP NOT NULL",
        ):
            with self.subTest(change=change):
                url = await self._run_in_scope([change])
                self.assertFalse(await _database_exists(url))

    async def test_an_empty_database_used_for_a_migration_is_dropped(self) -> None:
        url = await self._run_in_scope(["CREATE TABLE alembic_version (version_num varchar(32))"], tables=False)
        self.assertFalse(await _database_exists(url))

    async def test_an_untouched_empty_database_is_reused_empty(self) -> None:
        used = await self._run_in_scope([], tables=False)
        scope = postgres_support.begin_scope()
        try:
            url = scoped_database_url(tables=False)
            self.assertEqual(url, used)
            self.assertEqual(await _table_count(url), 0)
        finally:
            await self._finish_scope(scope)

    async def test_session_end_drops_the_databases_kept_for_reuse(self) -> None:
        url = await self._run_in_scope([])
        await asyncio.to_thread(postgres_support.end_session)
        self.assertFalse(await _database_exists(url))


class StaleTemplateTests(unittest.TestCase):
    def test_a_fresh_template_of_another_run_is_kept_and_an_old_one_dropped(self) -> None:
        fresh = postgres_support.TEMPLATE_PREFIX + "fresh" + secrets.token_hex(4)
        old = postgres_support.TEMPLATE_PREFIX + "old" + secrets.token_hex(4)
        now = datetime.now(timezone.utc)
        admin = postgres_support._admin_engine()
        try:
            with admin.connect() as conn:
                for name, built in ((fresh, now), (old, now - postgres_support.STALE_TEMPLATE_AGE * 2)):
                    conn.execute(text(f'CREATE DATABASE "{name}"'))
                    comment = postgres_support.TEMPLATE_COMMENT_PREFIX + built.isoformat()
                    conn.execute(text(f"COMMENT ON DATABASE \"{name}\" IS '{comment}'"))
                postgres_support._drop_stale_templates(conn, keep=postgres_support.freeze_template_name())
                left = set(conn.scalars(
                    text("SELECT datname FROM pg_database WHERE datname IN (:fresh, :old)"),
                    {"fresh": fresh, "old": old},
                ))
                conn.execute(text(f'DROP DATABASE IF EXISTS "{fresh}"'))
                conn.execute(text(f'DROP DATABASE IF EXISTS "{old}"'))
        finally:
            admin.dispose()
        self.assertEqual(left, {fresh})


class PostgresTestCaseTests(PostgresTestCase):
    async def test_each_test_gets_a_database_with_the_app_tables(self) -> None:
        async with self.Session() as session:
            session.add(Setting(key="case_key", value="1"))
            await session.commit()
            self.assertEqual(await session.scalar(select(Setting.value).where(Setting.key == "case_key")), "1")
