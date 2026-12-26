"""Restore a validated backup archive completely, or leave everything as it was.

Order of work:

1. Check free disk space (making room from old safety backups when needed), extract the archive
   inside the data directory and find a pg_restore that reads its dump. Restored files are copied
   next to their targets. Nothing live changes in this step.
2. Close the restore gate (jobs, bot updates and customer requests are held) and take the safety
   backup, so it holds exactly the state a rollback must return to.
3. Replace the database in one transaction that commits only when every table has the row count
   recorded in the backup (see ``backup_postgres``), then bring its schema up to this version.
4. Decide the ``.env`` (the backup's own when it has one, and its WEB_SECRET when the restored
   secrets need it), then swap every staged file in by rename.

A failure in step 3 or 4 undoes the swaps and restores the safety backup by itself. The journal
(``restore_journal``) records every step, so a restore cut off by a crash is undone on the next
start, and a restored service that cannot start is rolled back there as well.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from app.config import get_settings
from app.db.alembic_runner import upgrade_head
from app.services.backup_env import (
    prune_env_copies,
    ADDRESS_KEYS,
    UNREADABLE_SECRETS_WARNING,
    env_value,
    merge_restored_env,
    stored_secrets_readable,
    with_env_value,
    write_private_file,
)
from app.services.backup_postgres import (
    VERSION_MESSAGE,
    BackupDatabaseError,
    RestoreOutcomeUnknown,
    check_dump_readable,
    restore_database,
)
from app.services.backup_sql_stream import valid_row_counts
from app.services.pg_client_tools import client_major_for, install_pg_client
from app.services.restore_files import (
    FileSwap,
    apply_swap,
    discard_staged,
    stage_absent,
    stage_bytes,
    stage_copy,
    stage_empty_dir,
    undo_swap,
)
from app.services.restore_facts import capture_facts
from app.services.restore_gate import close_gate, open_gate
from app.services.restore_journal import (
    PHASE_APPLYING,
    PHASE_COMMITTED,
    PHASE_PREPARED,
    PHASE_ROLLBACK_FAILED,
    RestoreJournal,
    claim_journal,
    clear_journal,
    remove_work_dir,
    roll_back,
    save_journal,
)
from app.services.restore_review import start_review

logger = logging.getLogger(__name__)

WORK_DIR_NAME = ".restore-work"
# Folders under data/ a backup carries as they are. ``user_photos`` is left out on purpose: it is a
# cache of Telegram profile photos that refills itself.
DATA_TREES = ("uploads", "private", "guide_media", "broadcast_media", "pwa")
# Secret material: carried only by a backup that includes .env, like the bot token.
SECRET_TREES = ("certs",)
SECRET_FILES = ("webhook_secret.token",)
# Files inside a tree that describe a moment on the old server, not data.
TRANSIENT_TREE_FILES = frozenset({"certs/progress.json"})
POSTGRES_DUMP_MEMBER = "data/postgres.dump"
WEB_SECRET_MEMBER = "secrets/web_secret"
DISK_MARGIN_BYTES = 64 * 1024 * 1024
SAFETY_CREATED_BY_PREFIX = "safety:"
# A WEB_SECRET from an archive is written into .env, so it must be one plain token.
_SECRET_FORMAT = re.compile(r"^[A-Za-z0-9_\-+/=.]{16,256}$")

STEP_LABELS = {
    "tools": "نصب ابزار PostgreSQL",
    "safety": "پشتیبان ایمنی",
    "db": "بازیابی دیتابیس",
    "migrate": "به‌روزرسانی ساختار دیتابیس",
    "uploads": "بازیابی فایل‌ها",
    "env": "بازیابی .env",
}
UNSAFE_PATH_MESSAGE = "مسیر نامعتبر داخل بکاپ"
NOT_POSTGRES_BACKUP_MESSAGE = "این بکاپ دیتابیس PostgreSQL ندارد و قابل ریستور نیست."
DISK_MESSAGE = (
    "فضای خالی دیسک برای ریستور کافی نیست (لازم: {need}، آزاد: {free}). "
    "بکاپ‌های ایمنی قدیمی خودکار پاک شدند ولی کافی نبود؛ فضای دیسک را بیشتر کنید. هیچ تغییری اعمال نشد."
)
PENDING_RESTORE_MESSAGE = (
    "ریستور قبلی هنوز تمام نشده یا در انتظار بازگشت خودکار است؛ بعد از ری‌استارت سرویس خودکار کامل می‌شود."
)
MIGRATE_FAILED_MESSAGE = "به‌روزرسانی ساختار دیتابیس بکاپ به نسخهٔ فعلی پنل ناموفق بود."
STEP_FAILED_MESSAGE = "مرحلهٔ «{step}» ناموفق بود."
ROLLED_BACK_MESSAGE = (
    "ریستور انجام نشد و همه‌چیز خودکار به حالت قبل از ریستور برگشت؛ هیچ داده‌ای از دست نرفت. علت: {reason}"
)
INCOMPLETE_MESSAGE = (
    "ریستور بعد از جایگزینی دیتابیس ناموفق بود و چون بکاپ ایمنی ساخته نشده بود، فایل‌ها به حالت قبل "
    "برگشتند ولی دیتابیس همان بکاپ است. علت: {reason}"
)
ROLLBACK_FAILED_MESSAGE = (
    "ریستور انجام نشد و بازگشت خودکار هم کامل نشد؛ سرویس ری‌استارت می‌شود و بازگشت به بکاپ ایمنی "
    "دوباره خودکار انجام می‌شود. علت: {reason}"
)


ADDRESS_KEPT_WARNING = (
    "آدرس پنل بکاپ ({address}) روی این سرور کار نمی‌کند، چون گواهی SSL آن داخل بکاپ نبود یا آدرس، IP سرور "
    "قبلی بود؛ پنل و ربات با آدرس فعلی همین سرور کار می‌کنند. برای استفاده از دامنه، رکورد DNS آن را به IP "
    "این سرور بدهید و از تنظیمات ← SSL گواهی بگیرید."
)


class BackupRestoreRefused(ValueError):
    """The archive cannot be restored here; the message is safe to show to the admin."""


class RestoreRolledBack(RuntimeError):
    """The restore failed after changing data and everything was put back; the message is safe to show."""


class RestoreRollbackFailed(RuntimeError):
    """The restore failed and so did the automatic rollback; the journal keeps it for the next start."""


class RestoreIncomplete(RuntimeError):
    """The restore failed after replacing the database and there was no safety backup to return to."""


@dataclass(slots=True)
class RestorePaths:
    data_dir: Path
    root_dir: Path
    backup_dir: Path


@dataclass(slots=True)
class RestoreRequest:
    zip_path: Path
    manifest: dict[str, Any]
    restore_env: bool
    actor: str


@dataclass(slots=True)
class RestoreOutcome:
    restore_id: str
    safety_id: str | None = None
    warnings: list[str] = field(default_factory=list)
    env_restored: bool = False
    secret_adopted: bool = False


Report = Callable[..., None]
SafetyBackup = Callable[[], dict[str, Any]]


def work_root(data_dir: Path) -> Path:
    return data_dir / WORK_DIR_NAME


def clear_stale_work(data_dir: Path) -> None:
    """Delete work folders of earlier restores; only called by the restore holding the journal."""
    root = work_root(data_dir)
    if root.is_dir():
        shutil.rmtree(root, ignore_errors=True)


def _human(size: int) -> str:
    from app.services.formatting import format_bytes  # deferred: formatting pulls in the settings stack

    return format_bytes(size, precision=1)


def _archive_sizes(zip_path: Path) -> tuple[int, int]:
    """(all members expanded, the database dump) in bytes."""
    with zipfile.ZipFile(zip_path) as archive:
        infos = archive.infolist()
    total = sum(max(0, info.file_size) for info in infos)
    dump = sum(max(0, info.file_size) for info in infos if info.filename == POSTGRES_DUMP_MEMBER)
    return total, dump


def _created_by(zip_path: Path) -> str:
    sidecar = zip_path.with_suffix(".json")
    try:
        return str(json.loads(sidecar.read_text(encoding="utf-8")).get("created_by") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def _free_old_safety_backups(backup_dir: Path, *, keep: Path) -> None:
    """Delete every safety backup except the newest one; the admin's own backups are never touched."""
    safety = sorted(
        (p for p in backup_dir.glob("*.zip") if p != keep and _created_by(p).startswith(SAFETY_CREATED_BY_PREFIX)),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in safety[1:]:
        try:
            old.unlink(missing_ok=True)
            old.with_suffix(".json").unlink(missing_ok=True)
            logger.info("deleted old safety backup %s to make room for a restore", old.name)
        except OSError:
            logger.warning("could not delete old safety backup %s", old.name, exc_info=True)


def _needed_bytes(req: RestoreRequest, paths: RestorePaths) -> int:
    expanded, dump = _archive_sizes(req.zip_path)
    newest = max((p.stat().st_size for p in paths.backup_dir.glob("*.zip")), default=0)
    safety_estimate = max(newest, req.zip_path.stat().st_size)
    staged_files = max(0, expanded - dump)
    return expanded + staged_files + 2 * safety_estimate + DISK_MARGIN_BYTES


def disk_need(req: RestoreRequest, paths: RestorePaths) -> tuple[int, int]:
    """(bytes the restore needs, bytes free now), without freeing anything."""
    return _needed_bytes(req, paths), shutil.disk_usage(paths.data_dir).free


def human_size(size: int) -> str:
    return _human(size)


def ensure_disk_space(req: RestoreRequest, paths: RestorePaths) -> None:
    need = _needed_bytes(req, paths)
    free = shutil.disk_usage(paths.data_dir).free
    if free >= need:
        return
    _free_old_safety_backups(paths.backup_dir, keep=req.zip_path)
    free = shutil.disk_usage(paths.data_dir).free
    if free < need:
        raise BackupRestoreRefused(DISK_MESSAGE.format(need=_human(need), free=_human(free)))


def _link_or_copy(source: Path, dest: Path) -> None:
    """A private reference to the archive, so pruning old backups cannot delete it mid-restore."""
    try:
        os.link(source, dest)
    except OSError:
        shutil.copy2(source, dest)


def _extract(archive_path: Path, extract_root: Path, manifest: dict[str, Any]) -> Path:
    extract_root.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive_path) as archive:
        for info in archive.infolist():
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or ".." in name.split("/"):
                raise BackupRestoreRefused(UNSAFE_PATH_MESSAGE)
        archive.extractall(extract_root)
    dump = extract_root / POSTGRES_DUMP_MEMBER
    if str(manifest.get("db_engine") or "postgresql").strip().lower() != "postgresql" or not dump.is_file():
        raise BackupRestoreRefused(NOT_POSTGRES_BACKUP_MESSAGE)
    return dump


def _stage_data_files(extract_data: Path, data_dir: Path, restore_id: str) -> list[FileSwap]:
    """Staged copies of every restored data file; what the backup lacks keeps today's rules."""
    swaps = [
        stage_copy(extract_data / name, data_dir / name, restore_id)
        for name in ("web_admin.json", "setup_complete.flag")
        if (extract_data / name).is_file()
    ]
    in_progress = "setup_in_progress.flag"
    if (extract_data / in_progress).is_file():
        swaps.append(stage_copy(extract_data / in_progress, data_dir / in_progress, restore_id))
    elif (data_dir / in_progress).exists():
        swaps.append(stage_absent(data_dir / in_progress, restore_id))
    for tree in (*DATA_TREES, *SECRET_TREES):
        if (extract_data / tree).is_dir():
            swaps.append(stage_copy(extract_data / tree, data_dir / tree, restore_id))
        elif tree == "uploads":
            # The snapshot had no uploads: the restored panel starts with none either.
            swaps.append(stage_empty_dir(data_dir / tree, restore_id))
    swaps.extend(
        stage_copy(extract_data / name, data_dir / name, restore_id)
        for name in SECRET_FILES
        if (extract_data / name).is_file()
    )
    return swaps


def _backup_web_secret(extract_root: Path) -> str | None:
    try:
        value = (extract_root / WEB_SECRET_MEMBER).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return value if _SECRET_FORMAT.match(value) else None


def _env_after_restore(extract_root: Path, req: RestoreRequest, current: str) -> tuple[str, bool, bool]:
    """The .env to run with after the restore: (text, backup .env used, backup WEB_SECRET adopted).

    The restored secrets were encrypted with the backup server's WEB_SECRET. When they do not open
    with the key the panel would use, and the backup carries its key, that key is adopted, so a move
    to a new server needs nothing from the admin.
    """
    backup_env_file = extract_root / "env" / ".env"
    env_restored = bool(req.restore_env and backup_env_file.is_file())
    text = current
    if env_restored:
        backup_text = backup_env_file.read_text(encoding="utf-8")
        keep = () if address_follows(extract_root, backup_text) else ADDRESS_KEYS
        text = merge_restored_env(backup_text, current, keep=keep)
    effective = env_value(text, "WEB_SECRET") or get_settings().web_secret or ""
    backup_secret = _backup_web_secret(extract_root)
    if not backup_secret or backup_secret == effective:
        return text, env_restored, False
    database_url = get_settings().database_url
    if stored_secrets_readable(database_url, effective) is True:
        return text, env_restored, False
    if stored_secrets_readable(database_url, backup_secret) is False:
        return text, env_restored, False
    return with_env_value(text, "WEB_SECRET", backup_secret), env_restored, True


def address_warnings(extract_root: Path, req: RestoreRequest, current: str) -> list[str]:
    """Tell the admin when the backup's panel address was not taken over, and why."""
    backup_env_file = extract_root / "env" / ".env"
    if not (req.restore_env and backup_env_file.is_file()):
        return []
    backup_text = backup_env_file.read_text(encoding="utf-8")
    old_address = (env_value(backup_text, "PUBLIC_BASE_URL") or "").strip()
    if not old_address or address_follows(extract_root, backup_text):
        return []
    if old_address.rstrip("/") == (env_value(current, "PUBLIC_BASE_URL") or "").strip().rstrip("/"):
        return []
    return [ADDRESS_KEPT_WARNING.format(address=old_address[:200])]


def _certificate_domain(extract_root: Path) -> str:
    """The domain of the certificate the backup carries, or empty when it carries none."""
    certs = extract_root / "data" / "certs"
    if not (certs / "fullchain.pem").is_file() or not (certs / "privkey.pem").is_file():
        return ""
    try:
        meta = json.loads((certs / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(meta.get("domain") or "").strip().lower() if isinstance(meta, dict) else ""


def address_follows(extract_root: Path, backup_env_text: str) -> bool:
    """The backup's panel address can work here: it is the domain whose certificate comes along.

    The old server's IP address, or a domain without its certificate, never works on a new
    server, so those keep this server's own address and webhook.
    """
    host = (urlsplit(env_value(backup_env_text, "PUBLIC_BASE_URL") or "").hostname or "").lower()
    domain = _certificate_domain(extract_root)
    return bool(host) and host == domain


def _stage_env(env_text: str, current: str, paths: RestorePaths, restore_id: str) -> FileSwap | None:
    if env_text == current:
        return None
    target = paths.root_dir / ".env"
    if current:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        write_private_file(paths.root_dir / f".env.bak.restore.{stamp}", current)
        prune_env_copies(paths.root_dir)
    return stage_bytes(env_text.encode("utf-8"), target, restore_id)


def secrets_warnings(paths: RestorePaths) -> list[str]:
    """Warn when the restored secrets will not open with the WEB_SECRET in effect after restart."""
    env_path = paths.root_dir / ".env"
    env_text = env_path.read_text(encoding="utf-8") if env_path.is_file() else ""
    web_secret = env_value(env_text, "WEB_SECRET") or get_settings().web_secret or ""
    try:
        readable = stored_secrets_readable(get_settings().database_url, web_secret)
    except Exception:  # noqa: BLE001 - the check is advisory; the restore already succeeded
        logger.warning("could not check restored secrets", exc_info=True)
        return []
    return [UNREADABLE_SECRETS_WARNING] if readable is False else []


def _tighten_permissions(data_dir: Path) -> None:
    for folder in (data_dir, data_dir / "private"):
        try:
            if folder.is_dir():
                folder.chmod(0o700)
        except OSError:
            logger.warning("could not restrict permissions of %s", folder.name, exc_info=True)


def _new_journal(req: RestoreRequest, paths: RestorePaths, restore_id: str) -> RestoreJournal:
    """Make room, check it is enough, and record the restore before anything else is written."""
    work = work_root(paths.data_dir) / restore_id
    journal = RestoreJournal(
        restore_id=restore_id, phase=PHASE_PREPARED, work_dir=str(work), source=str(req.zip_path),
        actor=req.actor, started_at=datetime.now(timezone.utc).isoformat(),
    )
    if not claim_journal(paths.data_dir, journal):
        raise BackupRestoreRefused(PENDING_RESTORE_MESSAGE)
    try:
        clear_stale_work(paths.data_dir)
        ensure_disk_space(req, paths)
        work.mkdir(parents=True)
    except BaseException:
        clear_journal(paths.data_dir)
        raise
    return journal


def _ensure_dump_reader(dump: Path, manifest: dict[str, Any], report: Report) -> None:
    """Find a pg_restore for the dump, installing the client that wrote it when none can read it."""
    try:
        check_dump_readable(dump)
        return
    except BackupDatabaseError as exc:
        if str(exc) != VERSION_MESSAGE:
            raise
    report("tools")
    install_pg_client(client_major_for(manifest))
    check_dump_readable(dump)


def _prepare(
    journal: RestoreJournal, req: RestoreRequest, paths: RestorePaths, report: Report,
) -> tuple[Path, Path]:
    """Steps that change nothing live: extraction, dump check and staged copies of the files."""
    work = Path(journal.work_dir)
    source_copy = work / "source.zip"
    _link_or_copy(req.zip_path, source_copy)
    extract_root = work / "extract"
    dump = _extract(source_copy, extract_root, req.manifest)
    source_copy.unlink(missing_ok=True)
    _ensure_dump_reader(dump, req.manifest, report)
    journal.swaps = _stage_data_files(extract_root / "data", paths.data_dir, journal.restore_id)
    save_journal(paths.data_dir, journal)
    return extract_root, dump


def _abandon(journal: RestoreJournal, paths: RestorePaths) -> None:
    """Undo a restore that changed nothing live."""
    discard_staged(journal.swaps)
    remove_work_dir(journal)
    clear_journal(paths.data_dir)
    open_gate()


def _apply(
    journal: RestoreJournal, req: RestoreRequest, paths: RestorePaths, *, extract_root: Path, report: Report,
) -> RestoreOutcome:
    """Migrate the replaced database and swap the files in; the database was already replaced."""
    report("migrate")
    try:
        upgrade_head(get_settings().database_url)
    except Exception as exc:  # noqa: BLE001 - any migration error is undone by the caller's rollback
        logger.warning("migrating the restored database failed", exc_info=True)
        raise RuntimeError(MIGRATE_FAILED_MESSAGE) from exc
    report("env")
    env_path = paths.root_dir / ".env"
    current = env_path.read_text(encoding="utf-8") if env_path.is_file() else ""
    env_text, env_restored, adopted = _env_after_restore(extract_root, req, current)
    notes = address_warnings(extract_root, req, current)
    env_swap = _stage_env(env_text, current, paths, journal.restore_id)
    if env_swap is not None:
        journal.swaps.append(env_swap)
        save_journal(paths.data_dir, journal)
    report("uploads")
    for swap in journal.swaps:
        apply_swap(swap)
    _tighten_permissions(paths.data_dir)
    return RestoreOutcome(
        restore_id=journal.restore_id, safety_id=journal.safety_id, warnings=[*secrets_warnings(paths), *notes],
        env_restored=env_restored, secret_adopted=adopted,
    )


def _resolve_unknown_outcome(journal: RestoreJournal, paths: RestorePaths, exc: Exception, report: Report) -> None:
    """The database may or may not be the backup's: go back to the safety backup; always raises."""
    if journal.safety_path is None:
        _abandon(journal, paths)
        raise exc
    _rollback_after_failure(journal, paths, str(exc), report)


def _undo_without_safety(journal: RestoreJournal, paths: RestorePaths, reason: str) -> None:
    for swap in reversed(journal.swaps):
        undo_swap(swap)
    _abandon(journal, paths)
    raise RestoreIncomplete(INCOMPLETE_MESSAGE.format(reason=reason))


def _rollback_after_failure(journal: RestoreJournal, paths: RestorePaths, reason: str, report: Report) -> None:
    """Put files and database back; always raises."""
    report("rollback")
    try:
        roll_back(journal)
    except Exception as exc:  # noqa: BLE001 - recorded in the journal; the next start retries
        logger.exception("automatic rollback after a failed restore did not finish")
        journal.phase = PHASE_ROLLBACK_FAILED
        journal.rollback_attempts += 1
        save_journal(paths.data_dir, journal)
        raise RestoreRollbackFailed(ROLLBACK_FAILED_MESSAGE.format(reason=reason)) from exc
    remove_work_dir(journal)
    clear_journal(paths.data_dir)
    open_gate()
    raise RestoreRolledBack(ROLLED_BACK_MESSAGE.format(reason=reason))


def _failure_reason(exc: Exception, step: str) -> str:
    if isinstance(exc, BackupDatabaseError) or str(exc) == MIGRATE_FAILED_MESSAGE:
        return str(exc)
    return STEP_FAILED_MESSAGE.format(step=STEP_LABELS.get(step, step))


def _replace_database(
    journal: RestoreJournal, req: RestoreRequest, paths: RestorePaths, dump: Path, *,
    report: Report, safety_backup: SafetyBackup | None,
) -> dict[str, Any] | None:
    """Safety backup (with the gate closed) and the all-or-nothing database replacement.

    Returns what only the replaced database knew, for the review after the restart.
    """
    close_gate()
    if safety_backup is not None:
        report("safety")
        safety = safety_backup()
        journal.safety_id = safety.get("id")
        journal.safety_path = str(safety.get("path") or "") or None
        save_journal(paths.data_dir, journal)
    facts = capture_facts(get_settings().database_url)
    report("db", safety_id=journal.safety_id)
    journal.phase = PHASE_APPLYING
    save_journal(paths.data_dir, journal)
    restore_database(dump, table_rows=valid_row_counts(req.manifest.get("table_rows")) or None)
    return facts


def run_restore(
    req: RestoreRequest, paths: RestorePaths, *, report: Report, safety_backup: SafetyBackup | None,
) -> RestoreOutcome:
    """Restore ``req`` completely or roll back; raises with a message that is safe to show."""
    restore_id = f"{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid4().hex[:8]}"
    journal = _new_journal(req, paths, restore_id)
    progress = {"step": "validate"}

    def mark(step: str, **extra: Any) -> None:
        progress["step"] = step
        report(step, **extra)

    try:
        extract_root, dump = _prepare(journal, req, paths, mark)
        facts = _replace_database(journal, req, paths, dump, report=mark, safety_backup=safety_backup)
    except RestoreOutcomeUnknown as exc:
        _resolve_unknown_outcome(journal, paths, exc, report)
        raise  # unreachable: the helper above always raises
    except Exception:
        # The database transaction never committed: nothing live changed.
        _abandon(journal, paths)
        raise
    try:
        outcome = _apply(journal, req, paths, extract_root=extract_root, report=mark)
        # Before the restore counts as finished: the restarted service must never sell on data nobody compared.
        start_review(facts, restore_id=journal.restore_id, data_dir=paths.data_dir)
    except Exception as exc:  # noqa: BLE001 - every failure after the database changed is undone
        step = progress["step"]
        logger.warning("restore failed at %s after the database was replaced", step, exc_info=True)
        reason = _failure_reason(exc, step)
        if journal.safety_path is None:
            _undo_without_safety(journal, paths, reason)
        _rollback_after_failure(journal, paths, reason, report)
        raise  # unreachable: both helpers above always raise
    journal.phase = PHASE_COMMITTED
    journal.warnings = list(outcome.warnings)
    save_journal(paths.data_dir, journal)
    shutil.rmtree(extract_root, ignore_errors=True)
    return outcome
