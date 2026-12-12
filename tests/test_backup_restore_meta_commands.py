"""A restored dump can never make psql run a meta-command, whichever psql the server has.

``\\!`` in a dump fed to psql runs a shell command as the service user. With a psql that knows
``\\restrict`` the restore locks every meta-command with a key the dump cannot know; with an older
psql the scanner reads the dump as psql would and refuses it first. The pipeline tests run both
ways against a throwaway database with a stand-in pg_restore that prints fixed SQL; the round trip
test restores a real backup the scanner way.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services import backup as backup_mod
from app.services import backup_postgres as pg_backup
from app.services import backup_sql_stream as stream
from app.services.backup_sql_scanner import HostileDumpError, PsqlScriptScanner
from tests.test_backup_postgres_restore import _execute, _probe, pg_install  # noqa: F401 - pytest fixture, used by name
from tests.test_backup_restore_newer_client import RECREATE_PROBE, _restore_with

HIDDEN_SHELL_COMMANDS = {
    "after a statement on the same line": "SELECT 1; \\! touch {marker}\n",
    "after a comment on the same line": "/* x */ \\! touch {marker}\n",
    "after a COPY lookalike inside a function body": (
        "SET check_function_bodies = false;\n"
        "CREATE FUNCTION public.f() RETURNS void LANGUAGE plpgsql AS $$\n"
        "COPY public.settings (key) FROM stdin;\n"
        "$$;\n"
        "\\! touch {marker}\n"
    ),
    "after a COPY lookalike inside a block comment": (
        "/*\nCOPY public.settings (key) FROM stdin;\n*/\n\\! touch {marker}\n"
    ),
}


@pytest.fixture(params=[True, False], ids=["psql-restrict", "scanner"])
def psql_mode(request, monkeypatch):
    """Run the restore as with a psql that has ``\\restrict``, and as with one that has not."""
    monkeypatch.setattr(pg_backup, "psql_restricts", lambda _psql: request.param)
    return request.param


@pytest.mark.usefixtures("pg_install")
@pytest.mark.parametrize("payload", list(HIDDEN_SHELL_COMMANDS.values()), ids=list(HIDDEN_SHELL_COMMANDS))
def test_a_hidden_shell_command_is_refused_and_never_runs(tmp_path, psql_mode, payload):
    marker = tmp_path / "ran"
    sql = RECREATE_PROBE + payload.format(marker=marker).encode()

    with pytest.raises(pg_backup.BackupDatabaseError) as raised:
        _restore_with(tmp_path, sql, exit_code=0)

    assert not marker.exists()
    assert str(raised.value) == pg_backup.HOSTILE_MESSAGE
    assert _probe() == "snapshot"


@pytest.mark.usefixtures("pg_install")
def test_copy_data_with_backslashes_and_quotes_still_commits(tmp_path, psql_mode):
    sql = RECREATE_PROBE + (
        b"COPY public.settings (key, value) FROM stdin;\n"
        b"copy_probe\t\\\\! id ' $$ \\\\.\n"
        b"\\.\n"
        b"CREATE TABLE public.extra (note text DEFAULT 'it''s');\n"
    )

    _restore_with(tmp_path, sql, exit_code=0)

    assert _probe() == "restored"


@pytest.mark.usefixtures("pg_install")
def test_a_real_backup_restores_through_the_scanner(monkeypatch):
    monkeypatch.setattr(pg_backup, "psql_restricts", lambda _psql: False)
    _execute(
        "INSERT INTO settings (key, value) VALUES ('tricky', E'a\\\\! b ''q'' $$ \\\\. \\n c')",
        "COMMENT ON TABLE settings IS 'it''s /* not a comment */ -- nor this'",
    )
    created = backup_mod.create_backup(note="t", created_by="test")
    _execute("UPDATE settings SET value = 'changed' WHERE key = 'backup_probe'")

    result = backup_mod.restore_backup(Path(created["path"]), restore_env=False, restart=False, actor="test")

    assert result["ok"] is True, result
    assert _probe() == "snapshot"


def _scan(*lines: bytes) -> list[bool]:
    scanner = PsqlScriptScanner()
    results = [scanner.feed(line) for line in lines]
    scanner.finish()
    return results


class TestScanner:
    def test_quotes_comments_and_dollar_bodies_hide_backslashes(self):
        assert _scan(
            b"SELECT 'a\\b', E'it\\'s \\\\! x', \"we\"\"ird\\\", $$ \\! $$, $t$ $x$ \\! $t$; -- \\!\n",
            b"/* outer /* inner \\! */ still \\! */ SELECT 1;\n",
            b"CREATE FUNCTION f() RETURNS int LANGUAGE plpgsql AS $_$\n",
            b"BEGIN \\! RETURN 1; END\n",
            b"$_$;\n",
        ) == [False, False, False, False, False]

    def test_a_copy_statement_alone_on_its_line_starts_copy_data(self):
        assert _scan(b"SELECT 1;\n", b"COPY public.t (a, \"b c\") FROM stdin;\n") == [False, True]

    def test_casts_slices_and_identifiers_with_dollars_are_plain_sql(self):
        assert _scan(b"SELECT 'x'::text, a$b$c, $1, 1e5, (arr)[1:2];\n") == [False]

    @pytest.mark.parametrize(
        "line",
        [
            b"SELECT 1; \\! id\n",
            b"SELECT 'a\\'; \\! id --';\n",  # reads two ways, by standard_conforming_strings
            b"SELECT 1.e'\\'; \\! id --';\n",  # older psql splits ``1.e`` from the string
            b"SELECT $e'x';\n",
            b"SELECT :foo;\n",
            b"SELECT :'foo';\n",
            b"COPY t FROM stdin; SELECT 1;\n",
            b"SELECT stdin FROM t;\n",
            b"CREATE FUNCTION f() RETURNS int LANGUAGE sql BEGIN ATOMIC SELECT 1; END;\n",
        ],
    )
    def test_forms_psql_could_run_a_command_from_are_refused(self, line):
        with pytest.raises(HostileDumpError):
            _scan(line)

    def test_a_copy_statement_split_over_lines_is_refused(self):
        with pytest.raises(HostileDumpError):
            _scan(b"COPY t\n", b"FROM stdin;\n")

    def test_a_copy_lookalike_after_an_open_statement_does_not_start_copy_data(self):
        scanner = PsqlScriptScanner()
        assert scanner.feed(b"SELECT 'open\n") is False
        assert scanner.feed(b"COPY t FROM stdin;\n") is False
        with pytest.raises(HostileDumpError):
            scanner.finish()

    def test_a_dump_ending_inside_a_quote_is_refused(self):
        scanner = PsqlScriptScanner()
        scanner.feed(b"SELECT $x$ never closed\n")
        with pytest.raises(HostileDumpError):
            scanner.finish()


class TestScannerFilter:
    def test_restrict_markers_and_skipped_settings_are_dropped_between_statements(self):
        lines = [b"\\restrict abc\n", b"SET lock_timeout = 0;\n", b"SELECT 1;\n", b"\\unrestrict abc\n"]
        assert list(stream.filter_dump(lines, scanner=PsqlScriptScanner())) == [b"SELECT 1;\n"]

    def test_copy_data_is_passed_without_scanning(self):
        lines = [b"COPY public.t (a) FROM stdin;\n", b"\\! x ' $$\n", b"\\.\n", b"SELECT 1;\n"]
        assert list(stream.filter_dump(lines, scanner=PsqlScriptScanner())) == lines


class TestRestrictSupport:
    @pytest.mark.parametrize(
        ("version", "supported"),
        [
            ("psql (PostgreSQL) 16.15 (Ubuntu 16.15-0ubuntu0.24.04.1)", True),
            ("psql (PostgreSQL) 16.9", False),
            ("psql (PostgreSQL) 17.6", True),
            ("psql (PostgreSQL) 13.21", False),
            ("psql (PostgreSQL) 18.0", True),
            ("psql (PostgreSQL) 12.22", False),
            ("not psql", False),
        ],
    )
    def test_only_releases_with_restrict_get_the_lock(self, version, supported):
        assert stream.psql_supports_restrict(version) is supported

    def test_the_lock_comes_first_with_a_fresh_key(self):
        first, second = stream.new_restrict_key(), stream.new_restrict_key()
        assert first != second and first.isalnum()
        assert stream.prelude(first).startswith(f"\\restrict {first}\n".encode())
        assert not stream.prelude().startswith(b"\\")
