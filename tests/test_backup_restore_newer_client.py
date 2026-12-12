"""The restore's SQL stream: all or nothing, safe with any installed client version.

Every restore turns the dump into SQL with pg_restore and applies it through psql in one
transaction that commits only when the whole dump was read. A dump made by pg_dump 17 or later
sets ``transaction_timeout``, which a version 16 server rejects, so that setting is left out. The
pipeline tests drive it with a stand-in pg_restore that prints fixed SQL.
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from app.services import backup_postgres as pg_backup
from app.services import backup_sql_stream as stream
from tests.test_backup_postgres_restore import _probe, _scalar, pg_install  # noqa: F401 - pytest fixture, used by name

NEWER_SETTING = b"SET transaction_timeout = 0;\n"
# The prelude drops every table, so each stand-in dump brings back the probe table itself.
RECREATE_PROBE = (
    b"CREATE TABLE public.settings (id serial PRIMARY KEY, key varchar(128) UNIQUE, value text);\n"
    b"INSERT INTO public.settings (key, value) VALUES ('backup_probe', 'restored');\n"
)


def _fake_pg_restore(tmp_path: Path, sql: bytes, exit_code: int) -> str:
    """A stand-in for pg_restore that prints ``sql`` and exits with ``exit_code``."""
    body = tmp_path / "sql.out"
    body.write_bytes(sql)
    script = tmp_path / "pg_restore"
    script.write_text(f"#!/bin/sh\ncat '{body}'\nexit {exit_code}\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return str(script)


def _restore_with(tmp_path: Path, sql: bytes, exit_code: int, table_rows: dict[str, int] | None = None) -> None:
    target, env = pg_backup._connection()
    psql = pg_backup._require_tool("psql", server_major=pg_backup.server_major_version())
    pg_backup._apply_dump(
        _fake_pg_restore(tmp_path, sql, exit_code), tmp_path / "unused.dump", target, env,
        psql=psql, timeout=60, table_rows=table_rows,
    )


@pytest.mark.usefixtures("pg_install")
def test_a_dump_that_breaks_off_part_way_changes_nothing(tmp_path):
    sql = RECREATE_PROBE + b"CREATE TABLE half_restored (id int);\n"
    with pytest.raises(pg_backup.BackupDatabaseError):
        _restore_with(tmp_path, sql, exit_code=1)
    assert _probe() == "snapshot"
    assert _scalar("SELECT to_regclass('public.half_restored')") is None


@pytest.mark.usefixtures("pg_install")
def test_the_newer_client_setting_is_left_out_and_the_rest_commits(tmp_path):
    sql = NEWER_SETTING + b"SET transaction_timeout TO 0;\n" + RECREATE_PROBE
    _restore_with(tmp_path, sql, exit_code=0)
    assert _probe() == "restored"


@pytest.mark.usefixtures("pg_install")
def test_an_sql_error_rolls_back_everything_before_it(tmp_path):
    sql = RECREATE_PROBE + b"SELECT no_such_function();\n"
    with pytest.raises(pg_backup.BackupDatabaseError):
        _restore_with(tmp_path, sql, exit_code=0)
    assert _probe() == "snapshot"


@pytest.mark.usefixtures("pg_install")
def test_a_row_count_that_does_not_match_rolls_back_everything(tmp_path):
    with pytest.raises(pg_backup.BackupDatabaseError) as raised:
        _restore_with(tmp_path, RECREATE_PROBE, exit_code=0, table_rows={"settings": 2})
    assert str(raised.value) == pg_backup.VERIFY_MESSAGE
    assert _probe() == "snapshot"


@pytest.mark.usefixtures("pg_install")
def test_matching_row_counts_commit(tmp_path):
    _restore_with(tmp_path, RECREATE_PROBE, exit_code=0, table_rows={"settings": 1})
    assert _probe() == "restored"


@pytest.mark.usefixtures("pg_install")
def test_a_shell_command_in_the_dump_is_refused_and_nothing_runs(tmp_path):
    marker = tmp_path / "ran"
    sql = RECREATE_PROBE + f"\\! touch {marker}\n".encode()
    with pytest.raises(pg_backup.BackupDatabaseError) as raised:
        _restore_with(tmp_path, sql, exit_code=0)
    assert str(raised.value) == pg_backup.HOSTILE_MESSAGE
    assert not marker.exists()
    assert _probe() == "snapshot"


class TestFilter:
    def test_settings_an_older_server_rejects_and_the_dump_lock_timeout_are_left_out(self):
        lines = [b"SET lock_timeout = 0;\n", NEWER_SETTING, b"SET client_encoding = 'UTF8';\n"]
        assert list(stream.filter_dump(lines)) == [b"SET client_encoding = 'UTF8';\n"]

    def test_copy_data_is_passed_unchanged_even_when_it_looks_like_sql(self):
        lines = [
            b"COPY public.settings (id, key, value) FROM stdin;\n",
            b"SET transaction_timeout = 0;\tx\ty\n",
            b"\\N\tkey\tvalue\n",
            b"\\.\n",
            b"SET lock_timeout = 0;\n",
        ]
        assert list(stream.filter_dump(lines)) == lines[:4]

    def test_restrict_markers_are_dropped(self):
        lines = [b"\\restrict abc\n", b"SELECT 1;\n", b"\\unrestrict abc\n"]
        assert list(stream.filter_dump(lines)) == [b"SELECT 1;\n"]

    def test_any_other_meta_command_outside_copy_data_is_refused(self):
        with pytest.raises(stream.HostileDumpError):
            list(stream.filter_dump([b"SELECT 1;\n", b"\\! id\n"]))

    def test_the_public_schema_is_never_recreated(self):
        lines = [b"CREATE SCHEMA public;\n", b"COMMENT ON SCHEMA public IS 'standard public schema';\n"]
        assert list(stream.filter_dump(lines)) == []

    def test_row_counts_keep_only_well_formed_entries(self):
        counts = {"settings": 3, "x'; DROP TABLE y; --": 1, "flag": True, "neg": -1, "ok_2": 0, 5: 5}
        assert stream.valid_row_counts(counts) == {"settings": 3, "ok_2": 0}
        assert stream.valid_row_counts("nope") == {}
