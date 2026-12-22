"""The SQL a restore sends to psql: replace every panel object, then the dump, all in one transaction.

pg_restore turns the archive into plain SQL; this module wraps that SQL so psql applies it as one
unit:

* Session settings first (a bounded ``lock_timeout``), then ``BEGIN``.
* Every object the panel's role owns is dropped with ``CASCADE``. ``pg_restore --clean`` only drops
  what is inside the dump, so tables added by newer migrations kept references to the old tables
  and the restore of an older backup always failed. This works on every supported PostgreSQL
  version with the panel role's own rights (on 14 and older the ``public`` schema belongs to the
  superuser, so the schema itself is never dropped).
* With a psql that knows ``\\restrict`` (all current minor releases), the stream starts with
  ``\\restrict <random key>``: psql then refuses every backslash command, wherever it appears in
  the dump (``\\!`` would run a shell command). The dump's own ``\\restrict`` markers are dropped,
  since only this stream knows the key.
* With an older psql, ``PsqlScriptScanner`` reads the dump as psql would and refuses it before any
  line where psql could run a meta-command, also mid-line or after a COPY lookalike in a quote.
* The dump, without the settings an older server rejects and the dump's own ``lock_timeout = 0``,
  which would make the restore wait forever behind a stuck session.
* Optional check that every table has exactly the row count recorded when the backup was made.
* ``COMMIT`` only after the whole dump was read; a dump that breaks off ends without it and
  PostgreSQL rolls everything back.
"""

from __future__ import annotations

import json
import re
import secrets
from collections.abc import Iterable, Iterator, Mapping

from app.services.backup_sql_scanner import HostileDumpError, PsqlScriptScanner


RESTORE_LOCK_TIMEOUT = "30s"
TXID_MARKER = "pgclock_restore_txid"
VERIFY_ERROR_MARKER = "pgclock-restore-verify"
# Statements the stream leaves out (matched at the start of a line outside COPY data).
SKIPPED_STATEMENTS = (
    b"SET transaction_timeout",  # pg_dump 17+, unknown to older servers
    b"SET lock_timeout",  # the dump sets 0; the restore keeps its own bound
    b"CREATE SCHEMA public;",  # exists already; on PostgreSQL 14 it belongs to the superuser
    b"COMMENT ON SCHEMA public IS",
)
ALLOWED_META_COMMANDS = (b"\\restrict ", b"\\unrestrict ")
_COPY_START = re.compile(rb"^COPY\s.+\sFROM\s+stdin;\s*$", re.IGNORECASE)
_COPY_END = (b"\\.\n", b"\\.\r\n", b"\\.")
_TABLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
# First minor release of each major version whose psql has ``\\restrict``; every later major has it.
RESTRICT_FIRST_MINOR = {13: 22, 14: 19, 15: 14, 16: 10, 17: 6}
RESTRICT_ALL_FROM_MAJOR = 18
_PSQL_VERSION = re.compile(r"\(PostgreSQL\)\s+(\d+)(?:\.(\d+))?")

DROP_OWNED_OBJECTS_SQL = """
DO $pgclock_drop$
DECLARE
    obj record;
BEGIN
    FOR obj IN
        SELECT n.nspname FROM pg_namespace n
        WHERE n.nspowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)
          AND n.nspname <> 'public' AND n.nspname <> 'information_schema' AND n.nspname NOT LIKE 'pg\\_%'
    LOOP
        EXECUTE format('DROP SCHEMA IF EXISTS %I CASCADE', obj.nspname);
    END LOOP;
    FOR obj IN
        SELECT c.relname, c.relkind FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)
          AND c.relkind IN ('v', 'm', 'r', 'p', 'f', 'S')
          AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                          AND d.objid = c.oid AND d.deptype = 'e')
        ORDER BY CASE c.relkind WHEN 'v' THEN 0 WHEN 'm' THEN 1 WHEN 'S' THEN 3 ELSE 2 END, c.relname
    LOOP
        EXECUTE format(
            'DROP %s IF EXISTS public.%I CASCADE',
            CASE obj.relkind WHEN 'v' THEN 'VIEW' WHEN 'm' THEN 'MATERIALIZED VIEW'
                             WHEN 'f' THEN 'FOREIGN TABLE' WHEN 'S' THEN 'SEQUENCE' ELSE 'TABLE' END,
            obj.relname);
    END LOOP;
    FOR obj IN
        SELECT p.proname, pg_get_function_identity_arguments(p.oid) AS args FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public' AND p.proowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)
          AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass
                          AND d.objid = p.oid AND d.deptype = 'e')
    LOOP
        EXECUTE format('DROP ROUTINE IF EXISTS public.%I(%s) CASCADE', obj.proname, obj.args);
    END LOOP;
    FOR obj IN
        SELECT t.typname FROM pg_type t
        JOIN pg_namespace n ON n.oid = t.typnamespace
        LEFT JOIN pg_class c ON c.oid = t.typrelid
        WHERE n.nspname = 'public' AND t.typowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)
          AND t.typtype IN ('e', 'd', 'r', 'm', 'c') AND (t.typrelid = 0 OR c.relkind = 'c')
          AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_type'::regclass
                          AND d.objid = t.oid AND d.deptype = 'e')
    LOOP
        EXECUTE format('DROP TYPE IF EXISTS public.%I CASCADE', obj.typname);
    END LOOP;
END
$pgclock_drop$;
"""


def valid_row_counts(table_rows: object) -> dict[str, int]:
    """The manifest's row counts, keeping only well-formed table names and counts."""
    if not isinstance(table_rows, Mapping):
        return {}
    counts: dict[str, int] = {}
    for name, rows in table_rows.items():
        if not isinstance(name, str) or not _TABLE_NAME.match(name):
            continue
        if isinstance(rows, bool) or not isinstance(rows, int) or rows < 0:
            continue
        counts[name] = rows
    return counts


def verify_rows_sql(table_rows: Mapping[str, int]) -> bytes:
    """A block that fails the transaction when any table's row count differs from the backup's."""
    expected = json.dumps(valid_row_counts(table_rows), sort_keys=True).replace("'", "''")
    return (
        "DO $pgclock_verify$\n"
        "DECLARE item record; actual bigint;\n"
        "BEGIN\n"
        f"    FOR item IN SELECT key, value::bigint AS rows FROM jsonb_each_text('{expected}'::jsonb) LOOP\n"
        "        IF to_regclass(format('public.%I', item.key)) IS NULL THEN\n"
        f"            RAISE EXCEPTION '{VERIFY_ERROR_MARKER}: table % is missing', item.key;\n"
        "        END IF;\n"
        "        EXECUTE format('SELECT count(*) FROM public.%I', item.key) INTO actual;\n"
        "        IF actual <> item.rows THEN\n"
        f"            RAISE EXCEPTION '{VERIFY_ERROR_MARKER}: % has % rows, expected %', item.key, actual, item.rows;\n"
        "        END IF;\n"
        "    END LOOP;\n"
        "END\n"
        "$pgclock_verify$;\n"
    ).encode()


def psql_supports_restrict(version_output: str) -> bool:
    """Whether the psql that printed this ``--version`` line understands ``\\restrict``."""
    match = _PSQL_VERSION.search(version_output or "")
    if not match:
        return False
    major, minor = int(match.group(1)), int(match.group(2) or 0)
    if major >= RESTRICT_ALL_FROM_MAJOR:
        return True
    first = RESTRICT_FIRST_MINOR.get(major)
    return first is not None and minor >= first


def new_restrict_key() -> str:
    """A key for ``\\restrict`` that the dump cannot know, so it cannot lift the restriction."""
    return secrets.token_hex(32)


def prelude(restrict_key: str | None = None) -> bytes:
    """The meta-command lock (when given), session settings, ``BEGIN`` and the drop of every panel object."""
    lock = f"\\restrict {restrict_key}\n" if restrict_key else ""
    return (
        lock
        + f"SET lock_timeout = '{RESTORE_LOCK_TIMEOUT}';\n"
        "SET statement_timeout = 0;\n"
        "BEGIN;\n"
        # Read back from psql's messages, so a restore cut off at COMMIT can be asked about afterwards.
        f"DO $$ BEGIN RAISE WARNING '{TXID_MARKER} %', txid_current(); END $$;\n"
        + DROP_OWNED_OBJECTS_SQL
    ).encode()


def filter_dump(lines: Iterable[bytes], *, scanner: PsqlScriptScanner | None = None) -> Iterator[bytes]:
    """The dump's SQL without the skipped settings and the dump's own ``\\restrict`` markers.

    Without ``scanner`` a meta-command at the start of a line is refused (psql's ``\\restrict``
    covers the rest). With one, every line is checked the way psql reads it.
    """
    in_copy = False
    for line in lines:
        if in_copy:
            yield line
            if line in _COPY_END:
                in_copy = False
            continue
        if scanner is None:
            stripped = line.lstrip()
            if _is_dropped(stripped):
                continue
            if stripped.startswith(b"\\"):
                raise HostileDumpError("psql meta-command outside COPY data")
            in_copy = bool(_COPY_START.match(stripped))
        else:
            if scanner.at_statement_start and _is_dropped(line.lstrip()):
                continue
            in_copy = scanner.feed(line)
        yield line


def _is_dropped(stripped: bytes) -> bool:
    return stripped.startswith(ALLOWED_META_COMMANDS) or stripped.startswith(SKIPPED_STATEMENTS)
