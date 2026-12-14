"""Isolated PostgreSQL databases for tests.

Tests run against a real PostgreSQL server named by ``TEST_DATABASE_URL``.
Every test gets a database no other running test uses, so tests stay
independent, can commit, can open concurrent sessions and can run in
parallel under xdist. A database with the app tables is cloned from a
template built once per schema version (``CREATE DATABASE ... TEMPLATE``).

Cloning still copies the whole template, so a finished test's database is
reused by the next test in the same process when that is provably as good as
a fresh clone: its connections are closed, its schema still matches a fresh
clone's (catalog fingerprint), and its rows and sequences are reset. A test
that changed the schema in any way gets its database dropped instead.

* ``PostgresTestCase``: base class with ``self.engine`` and ``self.Session``.
* ``isolated_database``: async context manager for one database.
* ``scoped_database_url`` / ``scoped_async_engine`` / ``scoped_sync_engine``:
  plain functions for tests that build their own engine. Repeated calls in
  one test return the same database (the way one database file used to be
  shared); ``tests/conftest.py`` releases it when the test ends.

A missing ``TEST_DATABASE_URL`` is an error, not a skip, so a test can never
pass silently without a database behind it.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import secrets
import threading
import time
import unittest
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, ClassVar

from sqlalchemy import Engine, create_engine, make_url, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import URL
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateIndex, CreateTable

from app.db import Base

from app.db.models import BotUser

logger = logging.getLogger(__name__)

TEST_DATABASE_URL_ENV = "TEST_DATABASE_URL"
DATABASE_PREFIX = "pgct_db_"
TEMPLATE_PREFIX = "pgct_tmpl_"
_NAME_TOKEN_BYTES = 8
_TEMPLATE_HASH_CHARS = 16
TEMPLATE_COMMENT_PREFIX = "pgclock test template built "
# Another run may still be cloning a template for other models; leave it this long.
STALE_TEMPLATE_AGE = timedelta(days=1)
# Bump when _build_template changes what goes into the template besides the models.
_TEMPLATE_REVISION = 2
# Keeps add_shop_users' Telegram ids clear of the ones tests choose.
SHOP_TELEGRAM_ID_BASE = 9_000_000_000
# First value of every id sequence in a cloned database.
GENERATED_ID_START = 1_000_001
_DROP_ATTEMPTS = 20
_SESSION_DROP_ATTEMPTS = 100
_DROP_RETRY_SECONDS = 0.1
# Serializes template creation across xdist workers sharing one server.
_TEMPLATE_LOCK_KEY = 0x50474354
# Finished databases kept per kind (with or without tables) for reuse in this process.
_REUSABLE_LIMIT = 8
# How long a reset waits for a finished test's connections to end and for its locks.
_RESET_WAIT_MS = 5000

MISSING_URL_MESSAGE = (
    f"{TEST_DATABASE_URL_ENV} is not set. Tests need a PostgreSQL server, for example:\n"
    f"  export {TEST_DATABASE_URL_ENV}=postgresql+asyncpg://user:password@127.0.0.1:5432/pgclock_test\n"
    "Use a dedicated server and a superuser role, as CI does: every test creates its own\n"
    "database, and a few migration tests edit system catalogs."
)


class MissingTestDatabaseError(RuntimeError):
    """Raised when a database test runs without TEST_DATABASE_URL."""


@dataclass(slots=True)
class IsolatedDatabase:
    """A throwaway database and the handles a test needs."""

    url: str
    engine: AsyncEngine
    Session: async_sessionmaker[AsyncSession]


@dataclass(slots=True)
class DatabaseScope:
    """Databases created for one test (or for the session, outside any test)."""

    databases: dict[tuple[str, bool], str] = field(default_factory=dict)


def postgres_test_url() -> str:
    """Return the asyncpg URL of the test server, or fail loudly."""
    raw = os.environ.get(TEST_DATABASE_URL_ENV, "").strip()
    if not raw:
        raise MissingTestDatabaseError(MISSING_URL_MESSAGE)
    url = make_url(raw)
    if url.get_backend_name() != "postgresql":
        raise MissingTestDatabaseError(f"{TEST_DATABASE_URL_ENV} must point at PostgreSQL")
    return _render(url.set(drivername="postgresql+asyncpg"))


def _render(url: URL) -> str:
    return url.render_as_string(hide_password=False)


def _sync_url(async_url: str) -> str:
    return _render(make_url(async_url).set(drivername="postgresql+psycopg"))


def _url_for(database: str) -> str:
    return _render(make_url(postgres_test_url()).set(database=database))


def _quoted(identifier: str) -> str:
    # Names come only from this module (prefix + hex), never from test input.
    if not identifier.startswith((DATABASE_PREFIX, TEMPLATE_PREFIX)) or not identifier.replace("_", "").isalnum():
        raise ValueError("refusing to quote an identifier that was not generated here")
    return f'"{identifier}"'


def _admin_engine() -> Engine:
    return create_engine(_sync_url(postgres_test_url()), poolclass=NullPool, isolation_level="AUTOCOMMIT")


def _schema_fingerprint() -> str:
    dialect = postgresql.dialect()
    tables = sorted(Base.metadata.tables.values(), key=lambda table: table.name)
    statements = [str(CreateTable(table).compile(dialect=dialect)) for table in tables]
    statements += [
        str(CreateIndex(index).compile(dialect=dialect))
        for table in tables
        for index in sorted(table.indexes, key=lambda item: item.name or "")
    ]
    statements.append(f"template-revision {_TEMPLATE_REVISION}")
    return hashlib.sha256("\n".join(statements).encode()).hexdigest()[:_TEMPLATE_HASH_CHARS]


_frozen_template_name: str | None = None
_template_ready = False


def freeze_template_name() -> str:
    """Fix the template name for this run from the models as loaded at start-up.

    Called from tests/conftest.py before any test runs, so every xdist worker
    uses the same template even if a test changes the metadata at runtime.
    """
    global _frozen_template_name
    if _frozen_template_name is None:
        _frozen_template_name = TEMPLATE_PREFIX + _schema_fingerprint()
    return _frozen_template_name


def _ensure_template() -> str:
    """Return the template database holding the current tables, building it once."""
    global _template_ready
    name = freeze_template_name()
    if _template_ready:
        return name
    admin = _admin_engine()
    try:
        with admin.connect() as conn:
            conn.execute(text("SELECT pg_advisory_lock(:key)"), {"key": _TEMPLATE_LOCK_KEY})
            try:
                exists = conn.scalar(text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": name})
                if not exists:
                    _build_template(conn, name)
            finally:
                conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": _TEMPLATE_LOCK_KEY})
    finally:
        admin.dispose()
    _template_ready = True
    return name


def _build_template(admin_conn: Any, name: str) -> None:
    building = name + "_" + secrets.token_hex(4)
    admin_conn.execute(text(f"CREATE DATABASE {_quoted(building)}"))
    engine = create_engine(_sync_url(_url_for(building)), poolclass=NullPool)
    try:
        with engine.begin() as conn:
            Base.metadata.create_all(conn)
            _start_sequences_high(conn)
    finally:
        engine.dispose()
    # Renamed only once complete, so a crash never leaves a half-built template behind.
    admin_conn.execute(text(f"ALTER DATABASE {_quoted(building)} RENAME TO {_quoted(name)}"))
    built_at = datetime.now(timezone.utc).isoformat()
    admin_conn.execute(text(f"COMMENT ON DATABASE {_quoted(name)} IS '{TEMPLATE_COMMENT_PREFIX}{built_at}'"))
    _drop_stale_templates(admin_conn, keep=name)


def _drop_stale_templates(admin_conn: Any, *, keep: str) -> None:
    """Remove templates for other models once they are old enough that no run still clones them."""
    rows = admin_conn.execute(
        text(
            "SELECT datname, shobj_description(oid, 'pg_database') FROM pg_database "
            "WHERE datname LIKE :prefix AND datname <> :keep"
        ),
        {"prefix": TEMPLATE_PREFIX + "%", "keep": keep},
    ).all()
    cutoff = datetime.now(timezone.utc) - STALE_TEMPLATE_AGE
    for old, comment in rows:
        built_at = _template_built_at(comment)
        if built_at is not None and built_at > cutoff:
            continue
        try:
            admin_conn.execute(text(f"DROP DATABASE IF EXISTS {_quoted(old)}"))
        except DBAPIError:
            logger.warning("could not drop stale test template %s", old, exc_info=True)


def _template_built_at(comment: str | None) -> datetime | None:
    if not comment or not comment.startswith(TEMPLATE_COMMENT_PREFIX):
        return None
    try:
        return datetime.fromisoformat(comment[len(TEMPLATE_COMMENT_PREFIX):])
    except ValueError:
        return None


def _start_sequences_high(conn: Any) -> None:
    """Keep generated ids clear of the small explicit ids tests seed (id=1, id=2, ...)."""
    sequences = conn.scalars(
        text("SELECT sequence_name FROM information_schema.sequences WHERE sequence_schema = 'public'")
    ).all()
    for sequence in sequences:
        conn.execute(
            text("SELECT setval(CAST(:sequence AS regclass), :start, false)"),
            {"sequence": f'"{sequence}"', "start": GENERATED_ID_START},
        )


_USER_SCHEMA = "n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema'"

# Everything a test could change about a database besides rows and sequence
# positions. Two databases with the same fingerprint behave the same for tests.
_FINGERPRINT_SQL = text(
    f"""
SELECT md5(coalesce(string_agg(item, E'\n' ORDER BY item), '')) FROM (
  SELECT 'schema ' || n.nspname || ' ' || n.nspowner || ' ' || coalesce(n.nspacl::text, '') AS item
    FROM pg_namespace n WHERE {_USER_SCHEMA}
  UNION ALL SELECT 'rel ' || c.oid::regclass || ' ' || c.relkind::text || c.relpersistence::text
      || ' ' || c.relowner || ' ' || c.relrowsecurity || ' ' || coalesce(c.relacl::text, '')
      || ' ' || coalesce(c.reloptions::text, '')
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE {_USER_SCHEMA}
  UNION ALL SELECT 'column ' || a.attrelid::regclass || ' ' || a.attname || ' '
      || format_type(a.atttypid, a.atttypmod) || ' ' || a.attnotnull || ' '
      || coalesce(pg_get_expr(d.adbin, d.adrelid), '') || ' ' || a.attidentity::text || a.attgenerated::text
    FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
    LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
    WHERE a.attnum > 0 AND NOT a.attisdropped AND {_USER_SCHEMA}
  UNION ALL SELECT 'constraint ' || co.conrelid::regclass || ' ' || co.conname || ' ' || pg_get_constraintdef(co.oid)
    FROM pg_constraint co JOIN pg_namespace n ON n.oid = co.connamespace WHERE {_USER_SCHEMA}
  UNION ALL SELECT 'index ' || pg_get_indexdef(i.indexrelid)
    FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE {_USER_SCHEMA}
  UNION ALL SELECT 'sequence ' || s.seqrelid::regclass || ' ' || s.seqstart || ' ' || s.seqincrement
      || ' ' || s.seqmin || ' ' || s.seqmax || ' ' || s.seqcache || ' ' || s.seqcycle
    FROM pg_sequence s
  UNION ALL SELECT 'function ' || p.oid::regprocedure || ' ' || md5(coalesce(p.prosrc, ''))
    FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE {_USER_SCHEMA}
  UNION ALL SELECT 'type ' || t.oid::regtype
    FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
    WHERE {_USER_SCHEMA} AND t.typrelid = 0 AND t.typelem = 0
  UNION ALL SELECT 'enum ' || e.enumtypid::regtype || ' ' || e.enumlabel || ' ' || e.enumsortorder FROM pg_enum e
  UNION ALL SELECT 'view ' || c.oid::regclass || ' ' || md5(pg_get_viewdef(c.oid))
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relkind IN ('v', 'm') AND {_USER_SCHEMA}
  UNION ALL SELECT 'trigger ' || tg.tgrelid::regclass || ' ' || pg_get_triggerdef(tg.oid)
    FROM pg_trigger tg WHERE NOT tg.tgisinternal
  UNION ALL SELECT 'rule ' || r.ev_class::regclass || ' ' || r.rulename
    FROM pg_rewrite r JOIN pg_class c ON c.oid = r.ev_class WHERE c.relkind <> 'v'
  UNION ALL SELECT 'policy ' || pol.polrelid::regclass || ' ' || pol.polname FROM pg_policy pol
  UNION ALL SELECT 'event trigger ' || evtname FROM pg_event_trigger
  UNION ALL SELECT 'extension ' || extname || ' ' || extversion FROM pg_extension
  UNION ALL SELECT 'large objects ' || count(*) FROM pg_largeobject_metadata
  UNION ALL SELECT 'prepared ' || gid FROM pg_prepared_xacts WHERE database = current_database()
  UNION ALL SELECT 'database ' || datconnlimit || ' ' || datallowconn || ' ' || coalesce(datacl::text, '')
    FROM pg_database WHERE datname = current_database()
  UNION ALL SELECT 'setting ' || array_to_string(rs.setconfig, ',')
    FROM pg_db_role_setting rs JOIN pg_database db ON db.oid = rs.setdatabase
    WHERE db.datname = current_database()
) items
"""
)

# Ends the finished test's connections, waiting until each has exited.
_CLOSE_OTHER_CONNECTIONS_SQL = text(
    "SELECT pg_terminate_backend(pid, :wait_ms) FROM pg_stat_activity "
    "WHERE datname = current_database() AND pid <> pg_backend_pid()"
)

# Empties only the tables that hold rows (most tests touch a few of ~100) and
# puts every sequence back where a fresh clone starts it. DELETE on a handful of
# small tables is far cheaper than TRUNCATE, which recreates the files of every
# table it cascades to. Tables are retried until foreign keys allow the delete;
# rows that reference each other in a cycle fall back to TRUNCATE ... CASCADE.
_EMPTY_DATABASE_SQL = text(
    f"""
DO $reset$
DECLARE
  table_name regclass;
  has_rows boolean;
  filled text[] := '{{}}';
  blocked text[];
  candidate text;
BEGIN
  FOR table_name IN
    SELECT c.oid::regclass FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind IN ('r', 'p') AND {_USER_SCHEMA}
  LOOP
    EXECUTE format('SELECT EXISTS (SELECT 1 FROM %s)', table_name) INTO has_rows;
    IF has_rows THEN
      filled := filled || table_name::text;
    END IF;
  END LOOP;
  WHILE cardinality(filled) > 0 LOOP
    blocked := '{{}}';
    FOREACH candidate IN ARRAY filled LOOP
      BEGIN
        EXECUTE 'DELETE FROM ' || candidate;
      EXCEPTION WHEN foreign_key_violation THEN
        blocked := blocked || candidate;
      END;
    END LOOP;
    IF cardinality(blocked) = cardinality(filled) THEN
      EXECUTE 'TRUNCATE ' || array_to_string(blocked, ', ') || ' CASCADE';
      EXIT;
    END IF;
    filled := blocked;
  END LOOP;
  PERFORM setval(c.oid, {GENERATED_ID_START}, false)
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind = 'S' AND {_USER_SCHEMA};
END
$reset$
"""
)

_pool_lock = threading.Lock()
# Fingerprint of a fresh clone, per kind (True: app tables, False: empty).
_fresh_fingerprints: dict[bool, str] = {}
# Kind of every database this process created and has not dropped.
_database_kinds: dict[str, bool] = {}
_reusable: dict[bool, list[str]] = {True: [], False: []}


def _database_engine(url: str) -> Engine:
    return create_engine(_sync_url(url), poolclass=NullPool, isolation_level="AUTOCOMMIT")


def _fingerprint(url: str) -> str:
    engine = _database_engine(url)
    try:
        with engine.connect() as conn:
            return str(conn.scalar(_FINGERPRINT_SQL))
    finally:
        engine.dispose()


def _reset_to_fresh(url: str, *, tables: bool) -> bool:
    """Make a finished test's database equal to a fresh clone; False if it cannot be."""
    expected = _fresh_fingerprints.get(tables)
    engine = _database_engine(url)
    try:
        with engine.connect() as conn:
            conn.execute(_CLOSE_OTHER_CONNECTIONS_SQL, {"wait_ms": _RESET_WAIT_MS})
            conn.execute(text(f"SET lock_timeout = {_RESET_WAIT_MS}"))
            if expected is None or conn.scalar(_FINGERPRINT_SQL) != expected:
                return False
            conn.execute(_EMPTY_DATABASE_SQL)
            return True
    except DBAPIError:
        logger.debug("could not reset test database for reuse; dropping it", exc_info=True)
        return False
    finally:
        engine.dispose()


def release_database(url: str) -> None:
    """Hand a finished test's database to the next test, or drop it if it cannot be reset."""
    with _pool_lock:
        tables = _database_kinds.get(url)
        has_room = tables is not None and len(_reusable[tables]) < _REUSABLE_LIMIT
    if tables is not None and has_room and _reset_to_fresh(url, tables=tables):
        with _pool_lock:
            _reusable[tables].append(url)
        return
    with _pool_lock:
        _database_kinds.pop(url, None)
    if not drop_database(url):
        _undropped.append(url)


def _take_reusable(*, tables: bool) -> str | None:
    with _pool_lock:
        pool = _reusable[tables]
        return pool.pop() if pool else None


def create_database(*, tables: bool) -> str:
    """Return the asyncpg URL of a database in fresh-clone state that no running test uses."""
    reused = _take_reusable(tables=tables)
    if reused is not None:
        return reused
    url = _clone_database(tables=tables)
    with _pool_lock:
        _database_kinds[url] = tables
        is_first_of_kind = tables not in _fresh_fingerprints
    if is_first_of_kind:
        fingerprint = _fingerprint(url)
        with _pool_lock:
            _fresh_fingerprints.setdefault(tables, fingerprint)
    return url


def _clone_database(*, tables: bool) -> str:
    name = DATABASE_PREFIX + secrets.token_hex(_NAME_TOKEN_BYTES)
    template = f" TEMPLATE {_quoted(_ensure_template())}" if tables else ""
    admin = _admin_engine()
    try:
        with admin.connect() as conn:
            conn.execute(text(f"CREATE DATABASE {_quoted(name)}{template}"))
    finally:
        admin.dispose()
    return _url_for(name)


def drop_database(url: str, *, attempts: int = _DROP_ATTEMPTS) -> bool:
    """Drop a database made by create_database, closing any connection a test left open.

    FORCE cannot end an autovacuum worker, which runs as a superuser, when the
    test role is not one; such a worker finishes quickly, so retry for a while.
    Returns False if the database is still there.
    """
    name = make_url(url).database or ""
    admin = _admin_engine()
    try:
        with admin.connect() as conn:
            for attempt in range(attempts):
                try:
                    conn.execute(text(f"DROP DATABASE IF EXISTS {_quoted(name)} WITH (FORCE)"))
                    return True
                except DBAPIError:
                    if attempt == attempts - 1:
                        logger.warning("could not drop test database %s", name, exc_info=True)
                        return False
                    time.sleep(_DROP_RETRY_SECONDS)
    finally:
        admin.dispose()
    return False


# --- per-test scope, driven by tests/conftest.py ---------------------------

_session_scope = DatabaseScope()
_active_scope: DatabaseScope | None = None
# Databases an autovacuum worker kept busy at test end; retried once more at session end.
_undropped: list[str] = []


def begin_scope() -> DatabaseScope:
    global _active_scope
    _active_scope = DatabaseScope()
    return _active_scope


def end_scope(scope: DatabaseScope) -> None:
    global _active_scope
    if _active_scope is scope:
        _active_scope = None
    _drop_scope(scope)


def end_session() -> None:
    _drop_scope(_session_scope)
    with _pool_lock:
        pooled = _reusable[True] + _reusable[False]
        for pool in _reusable.values():
            pool.clear()
        for url in pooled:
            _database_kinds.pop(url, None)
    for url in pooled:
        if not drop_database(url):
            _undropped.append(url)
    for url in list(_undropped):
        if drop_database(url, attempts=_SESSION_DROP_ATTEMPTS):
            _undropped.remove(url)


def _drop_scope(scope: DatabaseScope) -> None:
    for url in scope.databases.values():
        release_database(url)
    scope.databases.clear()


def scoped_database_url(*, tables: bool = True, key: str = "") -> str:
    """Return the current test's database URL, creating the database on first use.

    Calls with the same ``tables`` and ``key`` share one database; pass a
    different ``key`` when a test needs a second, separate database.
    """
    scope = _active_scope or _session_scope
    slot = (key, tables)
    if slot not in scope.databases:
        scope.databases[slot] = create_database(tables=tables)
    return scope.databases[slot]


def scoped_async_engine(*, tables: bool = True, key: str = "", **kwargs: Any) -> AsyncEngine:
    """An async engine on the current test's database (app tables included by default)."""
    return create_async_engine(scoped_database_url(tables=tables, key=key), **kwargs)


def scoped_sync_engine(*, tables: bool = False, key: str = "", **kwargs: Any) -> Engine:
    """A sync engine on the current test's database; empty by default, for migration tests."""
    return create_engine(_sync_url(scoped_database_url(tables=tables, key=key)), **kwargs)


def _row_key(row: Any) -> tuple[str, Any]:
    table = row.__table__
    primary = [column.name for column in table.primary_key.columns]
    return table.name, tuple(getattr(row, name, None) for name in primary) if len(primary) > 1 else getattr(row, primary[0], None)


def _row_parents(row: Any, present: set[tuple[str, Any]]) -> set[tuple[str, Any]]:
    parents = set()
    for column in row.__table__.columns:
        value = getattr(row, column.key, None) if hasattr(row, column.key) else None
        if value is None:
            continue
        for foreign_key in column.foreign_keys:
            parent = (foreign_key.column.table.name, value)
            if parent in present and parent != _row_key(row):
                parents.add(parent)
    return parents


def dependency_levels(rows: list[Any]) -> list[list[Any]]:
    """Group ORM rows so every row comes after the rows its foreign keys point at.

    Without ``relationship()`` the unit of work does not order inserts across
    tables (or within one table) by foreign keys, so a seed list with explicit
    ids must be flushed level by level. Rows in a reference cycle end up last.
    """
    present = {_row_key(row) for row in rows}
    pending = {id(row): (row, _row_parents(row, present)) for row in rows}
    placed: set[tuple[str, Any]] = set()
    levels: list[list[Any]] = []
    while pending:
        ready = [row for row, parents in pending.values() if parents <= placed]
        if not ready:
            levels.append([row for row, _ in pending.values()])
            break
        levels.append(ready)
        placed |= {_row_key(row) for row in ready}
        for row in ready:
            del pending[id(row)]
    return levels


async def add_rows(session: AsyncSession, rows: Iterable[Any]) -> None:
    """``session.add_all`` for seed data, flushed in foreign-key order."""
    for level in dependency_levels(list(rows)):
        session.add_all(level)
        await session.flush()


async def add_shop_users(sessions: async_sessionmaker[AsyncSession], *shop_ids: int) -> None:
    """Insert the reseller users that shop-scoped test rows point at.

    PostgreSQL enforces foreign keys, so a row with ``reseller_id=41`` needs user 41.
    Telegram ids and referral codes are kept far from the small values tests use.
    """
    async with sessions() as session:
        session.add_all(
            BotUser(
                id=shop_id,
                telegram_id=SHOP_TELEGRAM_ID_BASE + shop_id,
                referral_code=f"test-shop-{shop_id}",
                role="reseller",
            )
            for shop_id in shop_ids
        )
        await session.commit()


@asynccontextmanager
async def isolated_database(*, create_tables: bool = False) -> AsyncIterator[IsolatedDatabase]:
    """Yield a database in fresh-clone state (tables only on request); release it afterwards."""
    url = await asyncio.to_thread(create_database, tables=create_tables)
    engine = create_async_engine(url)
    try:
        yield IsolatedDatabase(url=url, engine=engine, Session=async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()
        await asyncio.to_thread(release_database, url)


class PostgresTestCase(unittest.IsolatedAsyncioTestCase):
    """Base class giving every test ``self.engine`` and ``self.Session`` in its own database."""

    create_tables: ClassVar[bool] = True

    engine: AsyncEngine
    Session: async_sessionmaker[AsyncSession]
    database: IsolatedDatabase

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        context = isolated_database(create_tables=self.create_tables)
        self.database = await context.__aenter__()
        self.addAsyncCleanup(context.__aexit__, None, None, None)
        self.engine = self.database.engine
        self.Session = self.database.Session
