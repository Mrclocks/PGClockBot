"""The pre-restore report of one backup, worded in English for the terminal.

The checks come from ``restore_preflight`` (the same report the web panel shows in Persian); each
carries a stable code and its values, so the wording here never depends on the Persian text.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.cli.output import CliError, err, human_size, info, kv, ok, terminal_text, warn

BLOCKED_EXIT = 3
CONFIRM_WORD = "restore"

CHECK_TEXT: dict[str, str] = {
    "invalid": "The file is not a restorable backup: {error}",
    "version_newer": "The backup is from version {backup_version}, newer than this panel. "
                     "Update this panel first (channel: {channel}), then restore.",
    "version_ok": "Panel version is compatible (backup from {backup_version})",
    "tools_ready": "PostgreSQL client {major} is ready",
    "tools_install": "PostgreSQL client {major} is installed during the restore "
                     "(needs internet; the database server itself is not touched)",
    "disk_ok": "Enough disk space (needs {need}, free {free})",
    "disk_low": "Low disk space (needs {need}, free {free}); old safety backups are removed first",
    "env_included": ".env{with_cert} is in the backup: bot token, PasarGuard link and panel address move with it; "
                    "this server's database and port stay",
    "env_missing": "No .env in this backup: all data moves, but this server keeps its own bot token, "
                   "PasarGuard link and address",
    "panel_not_included": "PasarGuard's users, groups and nodes are not in this backup. If PasarGuard was reinstalled "
                          "too, restore its own backup first. Afterwards the bot connects to {panel_host}",
    "domain_no_cert": "Domain {host} moves without a certificate; issue one afterwards from the SSL menu",
    "domain_ok": "Domain {host} points to this server ({server_ip})",
    "domain_elsewhere": "Domain {host} does not point to this server ({server_ip}) yet: change its DNS A record. "
                        "Until then the panel opens on this server's IP",
    "old_server": "Stop the bot on the old server first, or both servers answer customers and run reminders",
    "web_login": "Web panel login becomes the old server's username and password",
    "safety_backup": "A safety backup of this server is taken first; a failed restore rolls back by itself",
}


def _value(key: str, value: Any) -> str:
    if key in {"need", "free"}:
        return human_size(value)
    if key == "with_cert":
        return " and the SSL certificate" if value else ""
    if key == "panel_host":
        return terminal_text(value) if value else "the PasarGuard this server is set to now"
    if key == "server_ip":
        return str(value or "unknown")
    if key == "error":
        return terminal_text(value or "unknown error")
    return terminal_text(value, empty_note="?")


def check_line(check: dict[str, Any]) -> str:
    """One check in English; an unknown code keeps whatever English its title has."""
    template = CHECK_TEXT.get(str(check.get("code") or ""))
    if template is None:
        return terminal_text(check.get("title") or "")
    values = {"with_cert": ""}
    values.update({key: _value(key, value) for key, value in (check.get("params") or {}).items()})
    try:
        return template.format(**values)
    except (KeyError, IndexError):
        return terminal_text(check.get("title") or "")


LEVEL_PRINTERS: dict[str, Callable[[str], None]] = {"ok": ok, "info": info, "warn": warn, "block": err}


def print_report(report: dict[str, Any]) -> None:
    facts = report.get("facts")
    if facts:
        kv("created", facts.get("created_at") or "?")
        kv("version", facts.get("app_version") or "?")
        kv("channel", facts.get("app_channel") or "?")
        kv("size", human_size(facts.get("size")))
        kv("includes .env", "yes" if facts.get("include_env") else "no")
        if facts.get("public_host"):
            kv("panel address", facts.get("public_host"))
    for check in report.get("checks") or []:
        LEVEL_PRINTERS.get(str(check.get("level")), info)(check_line(check))


def check_backup(path: Path) -> dict[str, Any]:
    """The pre-restore report of ``path`` as a plain dict. Blocking (hashes, DNS)."""
    from app.services.restore_preflight import preflight  # deferred: loads the backup engine
    from app.services.setup_wizard import detect_server_ip

    return preflight(path, server_ip=detect_server_ip).as_dict()


def require_typed_confirm() -> None:
    try:
        answer = input(f"  Type {CONFIRM_WORD} to replace this server's data: ").strip().lower()
    except EOFError:
        answer = ""
    if answer != CONFIRM_WORD:
        raise CliError("Aborted.", code=2)
