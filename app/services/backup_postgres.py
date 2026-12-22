"""PostgreSQL dump and restore for full backups.

A dump is taken from one exported snapshot together with the row count of every table, so a restore
can prove it brought back exactly what was saved.

A restore replaces every object the panel's role owns with the dump's content in one transaction
(see ``backup_sql_stream``) and commits only when the whole dump applied and every row count
matches. It therefore either replaces the whole database or leaves it exactly as it was. A restore
that loses a lock race (lock timeout, deadlock) is retried by itself. Tool output is logged on the
server; callers only see the Persian message of ``BackupDatabaseError``.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings
from app.db.engine_url import pg_connection_parts, to_sync_url
from app.services.backup_sql_scanner import HostileDumpError, PsqlScriptScanner
from app.services.backup_sql_stream import (
    TXID_MARKER,
    VERIFY_ERROR_MARKER,
    filter_dump,
    new_restrict_key,
    prelude,
    psql_supports_restrict,
    verify_rows_sql,
)

log = logging.getLogger(__name__)

DUMP_BASE_TIMEOUT_SEC = 600
DUMP_SEC_PER_DB_MB = 2
RESTORE_BASE_TIMEOUT_SEC = 900
RESTORE_SEC_PER_DUMP_MB = 20
MAX_TOOL_TIMEOUT_SEC = 6 * 3600
CHECK_TIMEOUT_SEC = 120
CONNECT_TIMEOUT_SEC = 15
# Pauses before each new attempt of a restore that lost a lock race.
TRANSIENT_RETRY_DELAYS_SEC = (5, 15, 30)
_TOOL_DIRS = (Path("/usr/bin"), Path("/usr/local/bin"), Path("/bin"))
# Debian and Ubuntu keep each installed PostgreSQL version's client tools under <dir>/<major>/bin.
_VERSIONED_TOOL_ROOT = Path("/usr/lib/postgresql")
SERVER_VERSION_TIMEOUT_SEC = 15
_MB = 1024 * 1024
# How long to ask the server whether a commit that was cut off landed.
COMMIT_CHECK_SEC = 60
COMMIT_CHECK_PAUSE_SEC = 2

MISSING_TOOL_MESSAGE = "ابزار {tool} روی سرور نصب نیست؛ بستهٔ postgresql-client را نصب کنید."
DUMP_FAILED_MESSAGE = "ساخت نسخهٔ دیتابیس ناموفق بود؛ جزئیات در لاگ سرور ثبت شد."
VERSION_MESSAGE = (
    "این بکاپ با نسخهٔ جدیدتری از PostgreSQL ساخته شده و هیچ‌کدام از ابزارهای نصب‌شده روی این سرور "
    "آن را نمی‌خوانند؛ بستهٔ postgresql-client هم‌نسخهٔ سرور مبدأ را نصب کنید."
)
UNREADABLE_MESSAGE = "فایل دیتابیس داخل بکاپ خوانده نشد؛ بکاپ ناقص یا آسیب‌دیده است."
BUSY_MESSAGE = (
    "دیتابیس با چند بار تلاش هم آزاد نشد و ریستور انجام نشد؛ هیچ تغییری اعمال نشد. "
    "چند دقیقه بعد دوباره تلاش کنید."
)
RESTORE_FAILED_MESSAGE = (
    "ریستور دیتابیس انجام نشد و دیتابیس بدون تغییر ماند؛ جزئیات در لاگ سرور ثبت شد."
)
TIMEOUT_MESSAGE = "عملیات دیتابیس بیش از حد طول کشید و متوقف شد؛ دیتابیس بدون تغییر ماند."
UNKNOWN_OUTCOME_MESSAGE = (
    "ارتباط با دیتابیس درست هنگام ثبت نهایی قطع شد و هنوز معلوم نیست بکاپ جایگزین شده است یا نه. "
    "وضعیت دیتابیس PostgreSQL سرور را بررسی کنید."
)
VERIFY_MESSAGE = (
    "داده‌های بازیابی‌شده با آمار ثبت‌شده در بکاپ یکی نبود و ریستور انجام نشد؛ دیتابیس بدون تغییر ماند. "
    "بکاپ ناقص یا دست‌کاری‌شده است."
)
HOSTILE_MESSAGE = "فایل دیتابیس بکاپ دستوری دارد که بکاپ‌های پنل هرگز ندارند؛ ریستور انجام نشد."
FOREIGN_OBJECT_MESSAGE = (
    "در دیتابیس جدولی هست که متعلق به کاربر پنل نیست و جای بکاپ را گرفته است؛ هیچ تغییری اعمال نشد. "
    "جزئیات در لاگ سرور ثبت شد."
)
PERMISSION_MESSAGE = (
    "کاربر دیتابیس پنل اجازهٔ جایگزینی همهٔ جدول‌ها را ندارد؛ هیچ تغییری اعمال نشد. جزئیات در لاگ سرور ثبت شد."
)
DISK_FULL_MESSAGE = "فضای دیسک سرور دیتابیس تمام شد و ریستور انجام نشد؛ دیتابیس بدون تغییر ماند."

# psql's answer to a backslash command after ``\\restrict``: the dump tried to run one.
RESTRICTED_MARKER = "backslash commands are restricted"

# Signs in tool output of a lock race another attempt can win.
TRANSIENT_MARKERS = (
    "deadlock detected",
    "lock timeout",
    "could not obtain lock",
    "could not serialize access",
    "terminating connection due to administrator command",
    "server closed the connection unexpectedly",
)


class BackupDatabaseError(RuntimeError):
    """A database backup or restore step failed; the message is safe to show to the admin."""


class _TransientRestoreError(BackupDatabaseError):
    """A restore attempt lost a lock race; nothing changed and another attempt may succeed."""


class RestoreOutcomeUnknown(BackupDatabaseError):
    """The final commit was sent and nobody could tell whether it landed: the database may be the backup's."""


@dataclass(slots=True)
class DumpResult:
    size: int
    table_rows: dict[str, int] = field(default_factory=dict)
    # Major versions of the pg_dump that wrote the dump and of the database server, when known.
    tool_major: int | None = None
    server_major: int | None = None


def _executable(path: Path) -> bool:
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


def _versioned_tools(name: str) -> list[Path]:
    """Every installed version's copy of ``name``, newest first."""
    try:
        found = [p for p in _VERSIONED_TOOL_ROOT.glob(f"*/bin/{name}") if p.parent.parent.name.isdigit()]
    except OSError:
        log.debug("listing %s failed", _VERSIONED_TOOL_ROOT, exc_info=True)
        return []
    return sorted(found, key=lambda p: int(p.parent.parent.name), reverse=True)


def find_tool(name: str, *, server_major: int | None = None) -> str | None:
    """Resolve a client tool even when systemd PATH is only ``.venv/bin``.

    With ``server_major``, the tool of that PostgreSQL version wins when it is installed. On Debian
    and Ubuntu ``/usr/bin/pg_dump`` runs the newest installed client, and a dump from a newer
    client carries settings an older server rejects on restore (``transaction_timeout`` from 17).
    """
    if server_major is not None:
        matching = _VERSIONED_TOOL_ROOT / str(int(server_major)) / "bin" / name
        if _executable(matching):
            return str(matching)
    found = shutil.which(name)
    if found:
        return found
    for path in [directory / name for directory in _TOOL_DIRS] + _versioned_tools(name):
        if _executable(path):
            return str(path)
    return None


def _candidate_tools(name: str, *, server_major: int | None) -> list[str]:
    """Every distinct installed ``name``: the server's own version first, then newest to oldest."""
    ordered: list[str] = []
    preferred = find_tool(name, server_major=server_major)
    for path in [preferred] + [str(p) for p in _versioned_tools(name) if _executable(p)]:
        if path and path not in ordered:
            ordered.append(path)
    return ordered


def newest_restore_client() -> int | None:
    """Major version of the newest installed pg_restore; it reads every older archive format."""
    majors = [client_major_version(tool) for tool in _candidate_tools("pg_restore", server_major=None)]
    known = [major for major in majors if major is not None]
    return max(known) if known else None


def _sync_engine():
    return create_engine(
        to_sync_url(get_settings().database_url), connect_args={"connect_timeout": CONNECT_TIMEOUT_SEC},
    )


_VERSION_LINE = re.compile(r"\b(\d+)(?:\.\d+)*\b")


def client_major_version(tool: str) -> int | None:
    """Major version of a PostgreSQL client tool (``pg_dump (PostgreSQL) 17.2`` -> 17)."""
    try:
        proc = subprocess.run([tool, "--version"], capture_output=True, text=True, timeout=CHECK_TIMEOUT_SEC, check=False)
    except (OSError, subprocess.SubprocessError):
        log.debug("could not read %s --version", tool, exc_info=True)
        return None
    match = _VERSION_LINE.search(proc.stdout or "")
    return int(match.group(1)) if match else None


def server_major_version() -> int | None:
    """Major version of the configured database server, or None when it cannot be read."""
    engine = create_engine(
        to_sync_url(get_settings().database_url), connect_args={"connect_timeout": SERVER_VERSION_TIMEOUT_SEC},
    )
    try:
        with engine.connect() as conn:
            number = int(conn.execute(text("SHOW server_version_num")).scalar_one())
    except (SQLAlchemyError, ValueError, TypeError):
        log.warning("could not read the database server version; using the default client tools", exc_info=True)
        return None
    finally:
        engine.dispose()
    return number // 10000


def _require_tool(name: str, *, server_major: int | None = None) -> str:
    tool = find_tool(name, server_major=server_major)
    if not tool:
        raise BackupDatabaseError(MISSING_TOOL_MESSAGE.format(tool=name))
    return tool


def _connection() -> tuple[list[str], dict[str, str]]:
    """Command-line target and environment; the password never appears in argv."""
    parts = pg_connection_parts(get_settings().database_url)
    env = os.environ.copy()
    env.pop("PGPASSWORD", None)
    if parts.get("password"):
        env["PGPASSWORD"] = str(parts["password"])
    args = [
        "--host", str(parts["host"]),
        "--port", str(parts["port"]),
        "--username", str(parts["user"]),
        "--dbname", str(parts["dbname"]),
    ]
    return args, env


def _run(cmd: list[str], env: dict[str, str], *, timeout: int, step: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        log.warning("%s timed out after %ss", step, timeout)
        raise BackupDatabaseError(TIMEOUT_MESSAGE) from exc
    except OSError as exc:
        log.warning("%s could not start", step, exc_info=True)
        raise BackupDatabaseError(MISSING_TOOL_MESSAGE.format(tool=Path(cmd[0]).name)) from exc


_FAILURE_CAUSES = (
    ((RESTRICTED_MARKER,), HOSTILE_MESSAGE),
    (("unsupported version", "server version mismatch", "aborting because of server version",
      "unrecognized configuration parameter"), VERSION_MESSAGE),
    ((VERIFY_ERROR_MARKER,), VERIFY_MESSAGE),
    (("no space left on device", "could not extend file"), DISK_FULL_MESSAGE),
    (("already exists",), FOREIGN_OBJECT_MESSAGE),
    (("must be owner", "permission denied"), PERMISSION_MESSAGE),
    (TRANSIENT_MARKERS, BUSY_MESSAGE),
)


def _failure_message(stderr: str, default: str) -> str:
    lowered = (stderr or "").lower()
    for markers, message in _FAILURE_CAUSES:
        if any(marker in lowered for marker in markers):
            return message
    return default


def _is_transient(stderr: str) -> bool:
    lowered = (stderr or "").lower()
    return VERIFY_ERROR_MARKER not in lowered and any(marker in lowered for marker in TRANSIENT_MARKERS)


def _bounded_timeout(base: int, extra: float) -> int:
    return int(min(MAX_TOOL_TIMEOUT_SEC, base + max(0.0, extra)))


def _count_rows(conn: Connection) -> dict[str, int]:
    """Exact row count of every ordinary and partitioned table in ``public``, in one query."""
    names = list(conn.execute(text(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') ORDER BY c.relname"
    )).scalars())
    if not names:
        return {}
    quote = conn.dialect.identifier_preparer.quote
    parts = [f"SELECT :t{i} AS name, count(*) AS n FROM public.{quote(name)}" for i, name in enumerate(names)]
    rows = conn.execute(text(" UNION ALL ".join(parts)), {f"t{i}": name for i, name in enumerate(names)})
    return {str(name): int(count) for name, count in rows}


def database_size() -> int:
    """Size of the database on disk in bytes, or 0 when it cannot be read."""
    engine = _sync_engine()
    try:
        with engine.connect() as conn:
            return int(conn.execute(text("SELECT pg_database_size(current_database())")).scalar_one())
    except SQLAlchemyError:
        log.warning("could not read the database size", exc_info=True)
        return 0
    finally:
        engine.dispose()


def dump_database(dest: Path) -> DumpResult:
    """Write a custom-format dump and count every table's rows from the same snapshot.

    The counting transaction exports its snapshot and pg_dump reads that snapshot, so the counts
    describe exactly the rows in the dump even while the panel keeps writing.
    """
    server_major = server_major_version()
    pg_dump = _require_tool("pg_dump", server_major=server_major)
    target, env = _connection()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.unlink(missing_ok=True)
    engine = _sync_engine()
    try:
        with engine.connect() as conn:
            conn = conn.execution_options(isolation_level="REPEATABLE READ")
            with conn.begin():
                snapshot = str(conn.execute(text("SELECT pg_export_snapshot()")).scalar_one())
                db_mb = int(conn.execute(text("SELECT pg_database_size(current_database())")).scalar_one()) / _MB
                table_rows = _count_rows(conn)
                cmd = [pg_dump, "--format=custom", "--no-owner", "--no-acl", f"--snapshot={snapshot}",
                       "--file", str(dest), *target]
                timeout = _bounded_timeout(DUMP_BASE_TIMEOUT_SEC, db_mb * DUMP_SEC_PER_DB_MB)
                proc = _run(cmd, env, timeout=timeout, step="pg_dump")
    except SQLAlchemyError as exc:
        log.warning("could not open the snapshot for pg_dump", exc_info=True)
        raise BackupDatabaseError(DUMP_FAILED_MESSAGE) from exc
    finally:
        engine.dispose()
    if proc.returncode != 0 or not dest.is_file() or dest.stat().st_size < 1:
        log.warning("pg_dump failed code=%s: %s", proc.returncode, (proc.stderr or proc.stdout or "")[:2000])
        raise BackupDatabaseError(_failure_message(proc.stderr, DUMP_FAILED_MESSAGE))
    return DumpResult(
        size=dest.stat().st_size, table_rows=table_rows,
        tool_major=client_major_version(pg_dump), server_major=server_major,
    )


def find_dump_reader(dump_path: Path, *, server_major: int | None) -> str:
    """The first installed pg_restore that can read this dump.

    A dump made by a newer pg_dump is unreadable to an older pg_restore, so every installed version is
    tried (the server's own first). Any of them can turn the dump into SQL for this server.
    """
    candidates = _candidate_tools("pg_restore", server_major=server_major)
    if not candidates:
        raise BackupDatabaseError(MISSING_TOOL_MESSAGE.format(tool="pg_restore"))
    messages: list[str] = []
    for tool in candidates:
        proc = _run([tool, "--list", str(dump_path)], os.environ.copy(), timeout=CHECK_TIMEOUT_SEC,
                    step="pg_restore --list")
        if proc.returncode == 0 and (proc.stdout or "").strip():
            return tool
        log.info("%s cannot read the dump: %s", tool, (proc.stderr or "")[:500])
        messages.append(_failure_message(proc.stderr, UNREADABLE_MESSAGE))
    raise BackupDatabaseError(VERSION_MESSAGE if VERSION_MESSAGE in messages else UNREADABLE_MESSAGE)


def check_dump_readable(dump_path: Path) -> str:
    """Read the dump's table of contents without touching the database; returns the reader used."""
    return find_dump_reader(dump_path, server_major=server_major_version())


def end_other_sessions() -> int:
    """Close the panel's other sessions on this database so the restore is not blocked.

    Only sessions of the panel's own role are closed (PostgreSQL allows nothing else without
    superuser); the service restarts right after a restore in any case.
    """
    engine = _sync_engine()
    try:
        with engine.begin() as conn:
            rows = conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND usename = current_user "
                    "AND pid <> pg_backend_pid()"
                )
            ).all()
    except SQLAlchemyError as exc:
        log.warning("could not close other database sessions before restore", exc_info=True)
        raise BackupDatabaseError(RESTORE_FAILED_MESSAGE) from exc
    finally:
        engine.dispose()
    return sum(1 for (closed,) in rows if closed)


def restore_timeout_for(dump_path: Path) -> int:
    """Time allowed for one restore attempt, growing with the dump."""
    try:
        size_mb = dump_path.stat().st_size / _MB
    except OSError:
        size_mb = 0.0
    return _bounded_timeout(RESTORE_BASE_TIMEOUT_SEC, size_mb * RESTORE_SEC_PER_DUMP_MB)


def restore_database(dump_path: Path, *, table_rows: Mapping[str, int] | None = None) -> None:
    """Replace the configured database with the dump, all or nothing.

    ``table_rows`` (from the backup's manifest) makes the restore commit only when every table has
    exactly that many rows. A lost lock race is retried after a pause; nothing changes in between.
    """
    server_major = server_major_version()
    reader = find_dump_reader(dump_path, server_major=server_major)
    psql = _require_tool("psql", server_major=server_major)
    target, env = _connection()
    timeout = restore_timeout_for(dump_path)
    delays = (0, *TRANSIENT_RETRY_DELAYS_SEC)
    for attempt, delay in enumerate(delays, start=1):
        if delay:
            time.sleep(delay)
        closed = end_other_sessions()
        if closed:
            log.info("closed %s panel database sessions before restore", closed)
        try:
            _apply_dump(reader, dump_path, target, env, psql=psql, timeout=timeout, table_rows=table_rows)
            return
        except _TransientRestoreError:
            log.warning("restore attempt %s of %s lost a lock race", attempt, len(delays))
    raise BackupDatabaseError(BUSY_MESSAGE)


@dataclass(slots=True)
class _PumpOutcome:
    hostile: bool = False
    # Set just before COMMIT is written: a failure before that point cannot have changed anything.
    commit_sent: bool = False


_TXID_LINE = re.compile(rf"{TXID_MARKER} (\d+)")


def _transaction_state(txid: int) -> str | None:
    """``committed``, ``aborted`` or ``in progress`` for a recent transaction; None when it cannot be read."""
    engine = _sync_engine()
    try:
        with engine.connect() as conn:
            return conn.execute(text("SELECT txid_status(:txid)"), {"txid": txid}).scalar_one()
    except SQLAlchemyError:
        log.warning("could not read the state of restore transaction %s", txid, exc_info=True)
        return None
    finally:
        engine.dispose()


def _commit_landed(stderr: str) -> bool:
    """Whether a restore that was cut off after sending COMMIT replaced the database.

    The server may still be finishing the commit, so it is asked for up to ``COMMIT_CHECK_SEC``;
    raises ``RestoreOutcomeUnknown`` when it gives no answer.
    """
    match = _TXID_LINE.search(stderr)
    if match is None:
        return False  # the transaction never began
    deadline = time.monotonic() + COMMIT_CHECK_SEC
    while True:
        state = _transaction_state(int(match.group(1)))
        if state in {"committed", "aborted"}:
            log.warning("restore was cut off at its commit; the server says: %s", state)
            return state == "committed"
        if time.monotonic() >= deadline:
            raise RestoreOutcomeUnknown(UNKNOWN_OUTCOME_MESSAGE)
        time.sleep(COMMIT_CHECK_PAUSE_SEC)


def psql_restricts(psql: str) -> bool:
    """Whether this psql can lock out meta-commands with ``\\restrict``; read from ``--version``."""
    proc = _run([psql, "--version"], os.environ.copy(), timeout=CHECK_TIMEOUT_SEC, step="psql --version")
    if proc.returncode == 0 and psql_supports_restrict(proc.stdout or ""):
        return True
    log.warning("psql %s has no \\restrict; the restore checks every dump line itself", psql)
    return False


def _pump_sql(
    producer: subprocess.Popen[bytes], sink: IO[bytes], outcome: _PumpOutcome, *, verify: bytes, restricted: bool,
) -> None:
    """Feed psql the prelude, the filtered dump and the checks; COMMIT only after a complete dump.

    ``restricted`` psql gets a fresh ``\\restrict`` key and refuses every meta-command itself; an
    older psql gets only lines the scanner has read the way psql will.
    """
    scanner = None if restricted else PsqlScriptScanner()
    try:
        sink.write(prelude(new_restrict_key() if restricted else None))
        for line in filter_dump(producer.stdout or (), scanner=scanner):
            sink.write(line)
        if producer.wait() == 0:
            if scanner is not None:
                scanner.finish()
            sink.write(verify)
            outcome.commit_sent = True
            sink.write(b"COMMIT;\n")
    except HostileDumpError:
        outcome.hostile = True
        log.warning("restore refused: the dump carries a psql meta-command")
        producer.kill()
    except (BrokenPipeError, ValueError):
        # psql stopped at an error and closed its input; its exit code reports the failure.
        log.debug("psql closed its input during restore", exc_info=True)
    finally:
        try:
            sink.close()
        except OSError:
            log.debug("closing psql input failed", exc_info=True)


def _apply_dump(
    pg_restore: str,
    dump_path: Path,
    target: list[str],
    env: dict[str, str],
    *,
    psql: str,
    timeout: int,
    table_rows: Mapping[str, int] | None = None,
) -> None:
    """One restore attempt: pg_restore turns the dump into SQL, psql applies it in one transaction."""
    to_sql = [pg_restore, "--no-owner", "--no-acl", "--file", "-", str(dump_path)]
    apply_sql = [psql, "--no-psqlrc", "--quiet", "--set", "ON_ERROR_STOP=1", "--output", os.devnull, *target]
    verify = verify_rows_sql(table_rows) if table_rows else b""
    restricted = psql_restricts(psql)
    outcome = _PumpOutcome()
    timed_out: subprocess.TimeoutExpired | None = None
    with tempfile.TemporaryFile() as restore_err, tempfile.TemporaryFile() as psql_err:
        try:
            producer = subprocess.Popen(to_sql, env=env, stdout=subprocess.PIPE, stderr=restore_err)
            consumer = subprocess.Popen(apply_sql, env=env, stdin=subprocess.PIPE, stderr=psql_err)
        except OSError as exc:
            log.warning("restore could not start its tools", exc_info=True)
            raise BackupDatabaseError(MISSING_TOOL_MESSAGE.format(tool="psql")) from exc
        pump = threading.Thread(
            target=_pump_sql,
            args=(producer, consumer.stdin, outcome),
            kwargs={"verify": verify, "restricted": restricted},
            daemon=True,
        )
        pump.start()
        try:
            consumer.wait(timeout=timeout)
            if producer.poll() is None:
                # psql stopped at an error and no longer reads: the converter's output is not needed.
                producer.kill()
            producer.wait(timeout=CHECK_TIMEOUT_SEC)
        except subprocess.TimeoutExpired as exc:
            for proc in (producer, consumer):
                proc.kill()
                proc.wait()
            log.warning("restore timed out after %ss", timeout)
            timed_out = exc
        finally:
            pump.join(timeout=5)
            if producer.stdout is not None:
                producer.stdout.close()
        restore_err.seek(0)
        psql_err.seek(0)
        stderr = (restore_err.read() + psql_err.read()).decode("utf-8", "replace")
    if outcome.hostile:
        raise BackupDatabaseError(HOSTILE_MESSAGE)
    if outcome.commit_sent and (timed_out or consumer.returncode != 0) and VERIFY_ERROR_MARKER not in stderr:
        if _commit_landed(stderr):
            return
    if timed_out:
        raise BackupDatabaseError(TIMEOUT_MESSAGE) from timed_out
    if consumer.returncode == 0 and producer.returncode == 0:
        return
    log.warning("restore failed pg_restore=%s psql=%s: %s", producer.returncode, consumer.returncode, stderr[:2000])
    if _is_transient(stderr):
        raise _TransientRestoreError(BUSY_MESSAGE)
    raise BackupDatabaseError(_failure_message(stderr, RESTORE_FAILED_MESSAGE))
