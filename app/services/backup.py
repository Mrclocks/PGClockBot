"""Full data backup / restore for PGClockBot (DB, uploads, credentials, env).

Archive format (ZIP):
  manifest.json
  data/postgres.dump           (pg_dump -Fc)
  data/web_admin.json          (if present)
  data/uploads/**, private/**, guide_media/**, broadcast_media/**, pwa/**   (if present)
  data/certs/**, data/webhook_secret.token   (only together with env/.env: secret material)
  data/setup_complete.flag     (if present)
  env/.env                     (optional; included by default for full restore)

The manifest records db_engine: postgresql. An archive without a PostgreSQL dump
(made by an install that did not run PostgreSQL) is refused.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import make_url

from app.config import DATA_DIR, ROOT_DIR, get_settings
from app.db.alembic_runner import alembic_config, current_revision
from app.services.backup_crypto import BackupPassphraseError, open_received
from app.services.backup_env import env_value, write_private_bytes, write_private_file
from app.services.backup_postgres import BackupDatabaseError, database_size, dump_database
from app.services.backup_restore import (
    DATA_TREES,
    NOT_POSTGRES_BACKUP_MESSAGE,
    SECRET_FILES,
    SECRET_TREES,
    TRANSIENT_TREE_FILES,
    PENDING_RESTORE_MESSAGE,
    WEB_SECRET_MEMBER,
    BackupRestoreRefused,
    RestoreIncomplete,
    RestorePaths,
    RestoreRequest,
    RestoreRollbackFailed,
    RestoreRolledBack,
    run_restore,
)
from app.services.restore_gate import open_gate
from app.services.restore_journal import load_journal
from app.services.update_channel import get_deployed_channel
from app.services.updates import is_newer, local_version

log = logging.getLogger(__name__)

BACKUP_DIR = DATA_DIR / "backups"
BACKUP_PREFIX = "pgclock-backup-"
MANIFEST_NAME = "manifest.json"
MAX_BACKUPS = 20
RESTORE_STATUS_FILE = DATA_DIR / "backup_restore.json"
# Outlives the restart that resets the progress status, so the admin still sees it.
RESTORE_NOTICE_FILE = DATA_DIR / "backup_restore_notice.json"
RESTORE_NOTICE_MAX_AGE_SEC = 7 * 24 * 3600
MAGIC = "pgclock-backup-v1"
# Limits against a hostile upload. A backup this panel makes is checked against them right away, so
# the admin never keeps an archive that a restore would refuse.
MAX_ARCHIVE_MEMBERS = 200_000
MAX_EXPANDED_BYTES = 20 * 1024 * 1024 * 1024
LIMIT_WARNING_SHARE = 0.8
LIMIT_WARNING_MESSAGE = (
    "حجم داده‌های بکاپ به سقف مجاز نزدیک است ({files} فایل، {size})؛ "
    "فایل‌های قدیمی و بی‌استفاده را پاک کنید تا بکاپ بعدی رد نشود."
)
INVALID_BUILD_MESSAGE = "بکاپ ساخته‌شده از بررسی سلامت رد شد و نگه داشته نشد. علت: {reason}"
NO_SPACE_MESSAGE = (
    "فضای خالی دیسک برای ساخت بکاپ کافی نیست (لازم: حدود {need}، آزاد: {free}). "
    "بکاپ‌های قدیمی را پاک کنید یا فضای دیسک را بیشتر کنید."
)
BUILD_DIR_PREFIX = ".build-"
BUILD_DIR_MAX_AGE_SEC = 24 * 3600
BUILD_MARGIN_BYTES = 64 * 1024 * 1024
# A compressed dump next to the live database, which also holds indexes and free space.
DUMP_SHARE_OF_DATABASE = 0.5

# The word an admin types in the web panel to confirm a restore; the route checks it again.
RESTORE_CONFIRM_PHRASE = "ریستور"

RESTORE_STEPS = [
    ("validate", "بررسی بکاپ", 10),
    ("tools", "نصب ابزار PostgreSQL", 18),
    ("safety", "پشتیبان ایمنی", 25),
    ("db", "بازیابی دیتابیس", 55),
    ("migrate", "به‌روزرسانی ساختار دیتابیس", 65),
    ("env", "بازیابی .env", 72),
    ("uploads", "بازیابی فایل‌ها", 80),
    ("rollback", "بازگرداندن به حالت قبل", 90),
    ("restart", "راه‌اندازی مجدد سرویس", 98),
    ("done", "تمام شد", 100),
]

_RESTORE_THREAD: threading.Thread | None = None
_STATUS_LOCK = threading.RLock()
AWAITING_RESTART_TIMEOUT_SEC = 12 * 60
STALE_RUNNING_TIMEOUT_SEC = 20 * 60
POSTGRES_DUMP_MEMBER = "data/postgres.dump"
DB_ENGINE = "postgresql"

# RLock: restore creates a safety backup while already holding the lock.
_lock = threading.RLock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _utcnow_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def database_label() -> str:
    """Name the configured database for the settings page, without the password."""
    try:
        url = make_url(get_settings().database_url)
    except Exception:  # noqa: BLE001 - a malformed URL is shown as unknown, never echoed
        log.debug("database_label: unreadable DATABASE_URL", exc_info=True)
        return "نامشخص"
    return f"PostgreSQL · {url.database or '—'}@{url.host or 'localhost'}"


def _sha256_file(path: Path, *, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            block = f.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _sha256_member(zf: zipfile.ZipFile, name: str, *, chunk: int = 1024 * 1024) -> str:
    """Hash one archive member in chunks; a database dump can be far larger than memory allows."""
    h = hashlib.sha256()
    with zf.open(name) as member:
        while block := member.read(chunk):
            h.update(block)
    return h.hexdigest()


NEWER_BACKUP_MESSAGE = (
    "این بکاپ با نسخهٔ جدیدتر پنل ({version}) ساخته شده است. "
    "اول پنل را به همان نسخه یا جدیدتر به‌روز کنید و بعد ریستور کنید."
)
RESTORE_FAILED_MESSAGE = "ریستور انجام نشد؛ جزئیات در لاگ سرور ثبت شد."
# Failures whose message already says what happened and is safe to show.
_SAFE_RESTORE_ERRORS = (
    BackupDatabaseError, BackupRestoreRefused, RestoreRolledBack, RestoreRollbackFailed, RestoreIncomplete,
)


def _schema_revision() -> str | None:
    """Alembic revision of the live database, or ``None`` when it cannot be read."""
    try:
        return current_revision(get_settings().database_url)
    except Exception:  # noqa: BLE001 - descriptive metadata must never fail a backup
        log.warning("could not read the schema revision for the backup manifest", exc_info=True)
        return None


def _revision_known(revision: str) -> bool:
    from alembic.script import ScriptDirectory
    from alembic.util import CommandError

    try:
        return ScriptDirectory.from_config(alembic_config()).get_revision(revision) is not None
    except CommandError:
        return False


def ensure_backup_not_newer(manifest: dict[str, Any]) -> None:
    """Refuse archives whose schema this code cannot start on after the restore."""
    revision = str(manifest.get("alembic_revision") or "").strip()
    version = str(manifest.get("app_version") or "").strip()
    if revision:
        newer = not _revision_known(revision)
    else:
        # Archives made before revisions were recorded only carry the app version.
        newer = bool(version) and is_newer(version, local_version())
    if newer:
        raise BackupRestoreRefused(NEWER_BACKUP_MESSAGE.format(version=version or "نامشخص"))


def _restore_error_text(exc: Exception) -> str:
    if isinstance(exc, _SAFE_RESTORE_ERRORS):
        return str(exc)
    return RESTORE_FAILED_MESSAGE


def ensure_backup_dir() -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    return BACKUP_DIR


def list_backups() -> list[dict[str, Any]]:
    ensure_backup_dir()
    items: list[dict[str, Any]] = []
    for path in sorted(BACKUP_DIR.glob(f"{BACKUP_PREFIX}*.zip"), reverse=True):
        try:
            st = path.stat()
            meta = read_manifest(path) or {}
            items.append(
                {
                    "id": path.stem.replace(BACKUP_PREFIX, "", 1),
                    "filename": path.name,
                    "path": str(path),
                    "size": st.st_size,
                    "size_human": _human_size(st.st_size),
                    "mtime": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
                    "created_at": meta.get("created_at") or datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
                    "app_version": meta.get("app_version") or "—",
                    "include_env": bool(meta.get("include_env")),
                    "files": meta.get("files") or [],
                    "sha256": meta.get("archive_sha256") or "",
                    "note": meta.get("note") or "",
                }
            )
        except Exception:
            log.exception("Failed reading backup %s", path)
    return items


def get_backup_path(backup_id: str) -> Path | None:
    backup_id = (backup_id or "").strip()
    if not backup_id or "/" in backup_id or "\\" in backup_id or ".." in backup_id:
        return None
    # Accept id or full filename stem
    candidates = [
        BACKUP_DIR / f"{BACKUP_PREFIX}{backup_id}.zip",
        BACKUP_DIR / f"{backup_id}.zip",
    ]
    if backup_id.endswith(".zip"):
        candidates.insert(0, BACKUP_DIR / backup_id)
    for p in candidates:
        if p.is_file() and p.resolve().parent == BACKUP_DIR.resolve():
            return p
    return None


def read_manifest(zip_path: Path) -> dict[str, Any] | None:
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            if MANIFEST_NAME not in zf.namelist():
                return None
            raw = zf.read(MANIFEST_NAME).decode("utf-8")
            data = json.loads(raw)
            return data if isinstance(data, dict) else None
    except Exception:
        return None


def validate_backup_archive(zip_path: Path) -> tuple[bool, str, dict[str, Any] | None]:
    if not zip_path.is_file():
        return False, "فایل بکاپ یافت نشد", None
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            if zf.testzip() is not None:
                return False, "آرشیو آسیب دیده است", None
            infos = zf.infolist()
            if len(infos) > MAX_ARCHIVE_MEMBERS:
                return False, "تعداد فایل‌های بکاپ بیش از حد مجاز است", None
            total_uncompressed = 0
            for info in infos:
                name = info.filename.replace("\\", "/")
                if name.startswith("/") or ".." in name.split("/"):
                    return False, "مسیر ناامن داخل بکاپ", None
                total_uncompressed += max(0, int(info.file_size or 0))
                if total_uncompressed > MAX_EXPANDED_BYTES:
                    return False, "حجم بازشدهٔ بکاپ بیش از حد مجاز است", None
            names = set(zf.namelist())
            if MANIFEST_NAME not in names:
                return False, "manifest.json موجود نیست", None
            manifest = json.loads(zf.read(MANIFEST_NAME).decode("utf-8"))
            if not isinstance(manifest, dict) or manifest.get("magic") != MAGIC:
                return False, "فرمت بکاپ نامعتبر است", None
            db_engine = str(manifest.get("db_engine") or DB_ENGINE).strip().lower()
            if db_engine != DB_ENGINE or POSTGRES_DUMP_MEMBER not in names:
                return False, NOT_POSTGRES_BACKUP_MESSAGE, None
            manifest["db_engine"] = DB_ENGINE
            # Verify declared file hashes when present (newer backups)
            files_meta = manifest.get("files")
            if isinstance(files_meta, list):
                for entry in files_meta:
                    if not isinstance(entry, dict):
                        continue
                    rel = str(entry.get("path") or "").replace("\\", "/")
                    expect = str(entry.get("sha256") or "").strip().lower()
                    if not rel or not expect or rel == MANIFEST_NAME:
                        continue
                    if rel not in names:
                        return False, f"فایل اعلام‌شده در بکاپ نیست: {rel}", None
                    if _sha256_member(zf, rel) != expect:
                        return False, f"هش فایل بکاپ نامعتبر است: {rel}", None
            return True, "ok", manifest
    except zipfile.BadZipFile:
        return False, "فایل ZIP معتبر نیست", None
    except Exception:  # noqa: BLE001 - any unreadable archive is reported the same safe way
        log.warning("backup archive check failed for %s", zip_path.name, exc_info=True)
        return False, "بکاپ قابل بررسی نیست؛ فایل آسیب‌دیده یا ناقص است.", None


def _copied_member(source: Path, data_tmp: Path) -> dict[str, Any]:
    rel = source.relative_to(DATA_DIR)
    dest = data_tmp / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, dest)
    return {"path": f"data/{rel.as_posix()}", "sha256": _sha256_file(dest), "size": dest.stat().st_size}


def _copy_data_files(data_tmp: Path, *, with_secrets: bool) -> list[dict[str, Any]]:
    """Copy the data folders (and, with ``with_secrets``, certificates and the webhook key) into the archive tree."""
    trees = DATA_TREES + (SECRET_TREES if with_secrets else ())
    members: list[dict[str, Any]] = []
    for tree_name in trees:
        tree = DATA_DIR / tree_name
        if not tree.is_dir():
            continue
        for path in sorted(tree.rglob("*")):
            rel = path.relative_to(DATA_DIR).as_posix()
            if path.is_file() and not path.is_symlink() and rel not in TRANSIENT_TREE_FILES:
                members.append(_copied_member(path, data_tmp))
    if with_secrets:
        members.extend(
            _copied_member(DATA_DIR / name, data_tmp) for name in SECRET_FILES if (DATA_DIR / name).is_file()
        )
    return members


def _data_files_size() -> int:
    total = 0
    for tree_name in DATA_TREES + SECRET_TREES:
        for path in (DATA_DIR / tree_name).rglob("*"):
            try:
                if path.is_file() and not path.is_symlink():
                    total += path.stat().st_size
            except OSError:
                log.debug("could not size %s for the backup", path, exc_info=True)
    return total


def _ensure_room_for_build() -> None:
    """Refuse before the long work when the disk cannot hold the copy and the archive made from it."""
    dump = int(database_size() * DUMP_SHARE_OF_DATABASE)
    need = 2 * (_data_files_size() + dump) + BUILD_MARGIN_BYTES
    free = shutil.disk_usage(BACKUP_DIR).free
    if free < need:
        raise BackupDatabaseError(NO_SPACE_MESSAGE.format(need=_human_size(need), free=_human_size(free)))


def _clear_abandoned_builds() -> None:
    """Remove build folders of runs that were killed; a fresh one may belong to another process."""
    for folder in BACKUP_DIR.glob(f"{BUILD_DIR_PREFIX}*"):
        try:
            if time.time() - folder.stat().st_mtime > BUILD_DIR_MAX_AGE_SEC:
                shutil.rmtree(folder)
        except OSError:
            log.warning("could not remove abandoned backup build %s", folder.name, exc_info=True)


def _limit_warning(files: list[dict[str, Any]]) -> str:
    size = sum(int(item["size"]) for item in files)
    share = max(len(files) / MAX_ARCHIVE_MEMBERS, size / MAX_EXPANDED_BYTES)
    if share < LIMIT_WARNING_SHARE:
        return ""
    return LIMIT_WARNING_MESSAGE.format(files=len(files), size=_human_size(size))


def _ensure_restorable(out_path: Path) -> None:
    """Check the archive the way a restore will; one that fails is deleted and reported."""
    valid, reason, _manifest = validate_backup_archive(out_path)
    if not valid:
        out_path.unlink(missing_ok=True)
        raise BackupDatabaseError(INVALID_BUILD_MESSAGE.format(reason=reason))


def _current_web_secret() -> str:
    env_path = ROOT_DIR / ".env"
    try:
        env_text = env_path.read_text(encoding="utf-8") if env_path.is_file() else ""
    except OSError:
        env_text = ""
    return (env_value(env_text, "WEB_SECRET") or get_settings().web_secret or "").strip()


def _add_web_secret(tmp_root: Path) -> dict[str, Any] | None:
    """Carry the key of the stored panel secrets, so a restore on a new server can read them."""
    secret = _current_web_secret()
    if not secret:
        return None
    dest = tmp_root / WEB_SECRET_MEMBER
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_private_file(dest, secret + "\n")
    return {"path": WEB_SECRET_MEMBER, "sha256": _sha256_file(dest), "size": dest.stat().st_size}


def create_backup(
    *,
    note: str = "",
    include_env: bool = False,
    created_by: str = "panel",
) -> dict[str, Any]:
    """Create a full backup ZIP under data/backups/. Thread-safe. Engine-aware.

    Phase 2 default: ``include_env=False`` (no tokens/secrets in the archive).
    Callers that need ``.env`` (safety-before-restore, baseline, explicit admin
    confirm) must pass ``include_env=True``.
    """
    with _lock:
        ensure_backup_dir()
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        stamp = _utcnow_stamp()
        backup_id = f"{stamp}-{uuid4().hex[:8]}"
        out_path = BACKUP_DIR / f"{BACKUP_PREFIX}{backup_id}.zip"
        db_engine = DB_ENGINE
        _clear_abandoned_builds()
        _ensure_room_for_build()

        # Built on the data disk: /tmp is often a small partition or memory.
        with tempfile.TemporaryDirectory(prefix=BUILD_DIR_PREFIX, dir=BACKUP_DIR) as tmp:
            tmp_root = Path(tmp)
            data_tmp = tmp_root / "data"
            data_tmp.mkdir(parents=True, exist_ok=True)

            dump_copy = data_tmp / "postgres.dump"
            dumped = dump_database(dump_copy)
            db_member = POSTGRES_DUMP_MEMBER
            files_meta: list[dict[str, Any]] = [
                {
                    "path": POSTGRES_DUMP_MEMBER,
                    "sha256": _sha256_file(dump_copy),
                    "size": dump_copy.stat().st_size,
                }
            ]

            # web_admin.json
            auth = DATA_DIR / "web_admin.json"
            if auth.is_file():
                dest = data_tmp / "web_admin.json"
                shutil.copy2(auth, dest)
                files_meta.append(
                    {
                        "path": "data/web_admin.json",
                        "sha256": _sha256_file(dest),
                        "size": dest.stat().st_size,
                    }
                )

            # setup flag
            for flag_name in ("setup_complete.flag", "setup_in_progress.flag"):
                flag = DATA_DIR / flag_name
                if flag.is_file():
                    dest = data_tmp / flag_name
                    shutil.copy2(flag, dest)
                    files_meta.append(
                        {
                            "path": f"data/{flag_name}",
                            "sha256": _sha256_file(dest),
                            "size": dest.stat().st_size,
                        }
                    )

            secrets_ok = include_env and (ROOT_DIR / ".env").is_file()
            files_meta.extend(_copy_data_files(data_tmp, with_secrets=secrets_ok))

            include_env_ok = False
            env_src = ROOT_DIR / ".env"
            if include_env and env_src.is_file():
                env_dir = tmp_root / "env"
                env_dir.mkdir(parents=True, exist_ok=True)
                env_dest = env_dir / ".env"
                shutil.copy2(env_src, env_dest)
                files_meta.append(
                    {
                        "path": "env/.env",
                        "sha256": _sha256_file(env_dest),
                        "size": env_dest.stat().st_size,
                    }
                )
                include_env_ok = True

            secret_meta = _add_web_secret(tmp_root)
            if secret_meta:
                files_meta.append(secret_meta)

            manifest = {
                "magic": MAGIC,
                "created_at": _now_iso(),
                "app_version": local_version(),
                "backup_id": backup_id,
                "created_by": created_by,
                "note": (note or "").strip()[:200],
                "include_env": include_env_ok,
                "db_engine": db_engine,
                "db_path": db_member,
                # Lets a restore refuse an archive from a newer schema than this code knows.
                "alembic_revision": _schema_revision(),
                # Exact counts from the dump's snapshot; a restore commits only when they match.
                "table_rows": dumped.table_rows,
                # A restore on a server with an older client installs this version first.
                "pg_dump_major": dumped.tool_major,
                "pg_server_major": dumped.server_major,
                # Which channel and address the backup came from: a restore can tell the admin
                # to update first, and check whether the domain points at the new server.
                "app_channel": get_deployed_channel(),
                "public_base_url": (get_settings().public_base_url or "").strip()[:300],
                "files": files_meta,
                "file_count": len(files_meta),
            }
            (tmp_root / MANIFEST_NAME).write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            out_fd = os.open(str(out_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(out_fd, "wb") as out_fp:
                with zipfile.ZipFile(out_fp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    zf.write(tmp_root / MANIFEST_NAME, MANIFEST_NAME)
                    for item in files_meta:
                        zf.write(tmp_root / item["path"], item["path"])

        _ensure_restorable(out_path)
        archive_sha = _sha256_file(out_path)
        sidecar = out_path.with_suffix(".json")
        manifest["archive_sha256"] = archive_sha
        manifest["archive_size"] = out_path.stat().st_size
        sidecar_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        sc_fd = os.open(str(sidecar), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(sc_fd, sidecar_bytes)
        finally:
            os.close(sc_fd)
        for p in (out_path, sidecar):
            try:
                p.chmod(0o600)
            except OSError:
                pass
        try:
            backups_root = out_path.parent
            backups_root.chmod(0o700)
            DATA_DIR.chmod(0o700)
        except OSError:
            pass

        _prune_old_backups()

        return {
            "ok": True,
            "id": backup_id,
            "filename": out_path.name,
            "path": str(out_path),
            "size": out_path.stat().st_size,
            "size_human": _human_size(out_path.stat().st_size),
            "sha256": archive_sha,
            "include_env": include_env_ok,
            "app_version": local_version(),
            "created_at": manifest["created_at"],
            "file_count": manifest["file_count"],
            "note": manifest["note"],
            "db_engine": db_engine,
            "limit_warning": _limit_warning(files_meta),
        }


def delete_backup(backup_id: str) -> bool:
    path = get_backup_path(backup_id)
    if not path:
        return False
    with _lock:
        try:
            path.unlink(missing_ok=True)
            sidecar = path.with_suffix(".json")
            sidecar.unlink(missing_ok=True)
            return True
        except Exception:
            log.exception("delete_backup failed")
            return False


def _restore_is_active() -> bool:
    status = read_restore_status()
    return bool(status.get("state") == "running" or status.get("awaiting_restart"))


def restore_pending() -> bool:
    """A restore journal exists: a restore is running, awaiting its first start, or must be rolled back."""
    return load_journal(DATA_DIR) is not None


def restore_in_progress() -> bool:
    """A restore is running or waiting for its restart; nothing else may restart the panel meanwhile."""
    return _restore_is_active() or _restore_thread_alive()


def prune_backups(keep: int) -> int:
    """Keep exactly the ``keep`` newest backups and delete the rest; returns how many were removed.

    Nothing is deleted while a restore is running, because it reads one of these files.
    """
    keep = max(1, int(keep))
    with _lock:
        if _restore_is_active():
            return 0
        zips = sorted(BACKUP_DIR.glob(f"{BACKUP_PREFIX}*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
        removed = 0
        for old in zips[keep:]:
            try:
                old.unlink(missing_ok=True)
                old.with_suffix(".json").unlink(missing_ok=True)
                removed += 1
            except OSError:
                log.warning("could not delete old backup %s", old.name, exc_info=True)
        return removed


def _prune_old_backups() -> None:
    """Safety cap for callers that do not know the configured retention (CLI, safety backups)."""
    prune_backups(MAX_BACKUPS)


def _default_restore_status() -> dict[str, Any]:
    return {
        "state": "idle",  # idle | running | done | error
        "percent": 0,
        "step": "",
        "step_key": "",
        "stage_key": "",  # the last step of the restore itself: still known after it was undone or failed
        "message": "",
        "started_at": None,
        "finished_at": None,
        "actor": None,
        "source": None,
        "safety_id": None,
        "db_engine": None,
        "error": None,
        "awaiting_restart": False,
        "restart_required": False,
        "pre_boot_id": None,
    }


def _replace_restore_status(data: dict[str, Any]) -> dict[str, Any]:
    """Overwrite restore status entirely (does not merge)."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _STATUS_LOCK:
        payload = _default_restore_status()
        payload.update(data)
        tmp = RESTORE_STATUS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(RESTORE_STATUS_FILE)
        return payload


def _set_restore_status(payload: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _STATUS_LOCK:
        cur = _default_restore_status()
        if RESTORE_STATUS_FILE.exists():
            try:
                existing = json.loads(RESTORE_STATUS_FILE.read_text(encoding="utf-8"))
                if isinstance(existing, dict):
                    cur.update(existing)
            except Exception:
                log.debug("_set_restore_status: ignored failure", exc_info=True)
        cur.update(payload)
        tmp = RESTORE_STATUS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(RESTORE_STATUS_FILE)


def read_restore_status() -> dict[str, Any]:
    if not RESTORE_STATUS_FILE.exists():
        return _default_restore_status()
    try:
        with _STATUS_LOCK:
            data = json.loads(RESTORE_STATUS_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return _default_restore_status()
        base = _default_restore_status()
        base.update(data)
        return base
    except Exception:
        return _default_restore_status()


def clear_idle_restore_status() -> dict[str, Any]:
    """Reset progress UI when nothing active remains (after ?ok= success flash)."""
    st = read_restore_status()
    if st.get("state") == "running" and _restore_thread_alive():
        return st
    if st.get("awaiting_restart") and _restore_thread_alive():
        return st
    return _replace_restore_status(_default_restore_status())


def _set_restore_step(key: str, message: str | None = None, **extra: Any) -> None:
    meta = next((s for s in RESTORE_STEPS if s[0] == key), None)
    if not meta:
        _set_restore_status({"step_key": key, "message": message or key, **extra})
        return
    # Mid-flight steps stay running; only done/restart finals use _finish_*.
    running = key not in {"done"}
    if key != "rollback":
        extra = {"stage_key": key, **extra}
    _set_restore_status(
        {
            "state": "running" if running else "done",
            "step_key": key,
            "step": meta[1],
            "percent": meta[2],
            "message": message or meta[1],
            **extra,
        }
    )


def _finish_restore_ok(
    message: str,
    *,
    awaiting_restart: bool = False,
    restart_required: bool = False,
    **extra: Any,
) -> None:
    pre_boot = None
    if awaiting_restart:
        try:
            from app.runtime import BOOT_ID

            pre_boot = BOOT_ID
        except Exception:
            pre_boot = None
    if restart_required:
        key = "restart"
        state = "error"
    elif awaiting_restart:
        key = "restart"
        state = "done"
    else:
        key = "done"
        state = "done"
    meta = next((s for s in RESTORE_STEPS if s[0] == key), RESTORE_STEPS[-1])
    _set_restore_status(
        {
            "state": state,
            "step_key": key,
            "stage_key": key,
            "step": meta[1],
            "percent": meta[2],
            "message": message,
            "finished_at": _now_iso(),
            "awaiting_restart": bool(awaiting_restart),
            "restart_required": bool(restart_required),
            "pre_boot_id": pre_boot,
            "error": message if restart_required else None,
            **extra,
        }
    )


def _finish_restore_error(err: Exception | str, **extra: Any) -> None:
    msg = str(err)
    if isinstance(err, Exception):
        log.exception("restore_backup failed")
    else:
        log.error("restore failed: %s", msg)
    _set_restore_status(
        {
            "state": "error",
            "step_key": "error",
            "step": "خطا",
            "message": msg,
            "error": msg,
            "finished_at": _now_iso(),
            "awaiting_restart": False,
            "restart_required": False,
            **extra,
        }
    )


def _restore_thread_alive() -> bool:
    t = _RESTORE_THREAD
    return bool(t is not None and t.is_alive())


def _parse_iso(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except Exception:
        return None


def _restore_age_seconds(iso_ts: str | None) -> float | None:
    ts = _parse_iso(iso_ts)
    if ts is None:
        return None
    return max(0.0, datetime.now(timezone.utc).timestamp() - ts)


def resolve_stale_restore_status() -> dict[str, Any]:
    """Recover stuck backup_restore.json so the restore UI stays usable."""
    st = read_restore_status()
    if st.get("state") == "running":
        if _restore_thread_alive():
            return st
        age = _restore_age_seconds(st.get("started_at")) or _restore_age_seconds(st.get("finished_at"))
        if age is None or age >= 30:
            _finish_restore_error("عملیات ریستور ناتمام ماند. دوباره تلاش کنید.")
            return read_restore_status()
        return st

    if st.get("awaiting_restart"):
        age = _restore_age_seconds(st.get("finished_at")) or _restore_age_seconds(st.get("started_at"))
        pre_boot = st.get("pre_boot_id")
        try:
            from app.runtime import BOOT_ID

            cur_boot = BOOT_ID
        except Exception:
            cur_boot = None
        restarted = bool(pre_boot and cur_boot and str(pre_boot) != str(cur_boot))
        if restarted:
            return clear_idle_restore_status()
        if age is not None and age >= AWAITING_RESTART_TIMEOUT_SEC:
            _set_restore_status(
                {
                    "state": "error",
                    "awaiting_restart": False,
                    "restart_required": True,
                    "message": "راه‌اندازی مجدد طولانی شد. یک‌بار: sudo systemctl restart pgclockbot",
                    "error": "راه‌اندازی مجدد طولانی شد. یک‌بار: sudo systemctl restart pgclockbot",
                    "finished_at": _now_iso(),
                }
            )
            return read_restore_status()
    return st


def _do_restore_thread(
    zip_path: Path,
    *,
    restore_env: bool,
    safety_backup: bool,
    restart: bool,
    actor: str,
) -> None:
    try:
        result = restore_backup(
            zip_path,
            restore_env=restore_env,
            safety_backup=safety_backup,
            restart=restart,
            actor=actor,
        )
        if not result.get("ok"):
            # restore_backup already wrote error status when it failed mid-flight;
            # early validate failure must still finish the status file.
            st = read_restore_status()
            if st.get("state") == "running":
                _finish_restore_error(result.get("error") or "ریستور ناموفق", actor=actor)
    except Exception as e:
        _finish_restore_error(e)


def start_restore_async(
    zip_path: Path,
    *,
    restore_env: bool = True,
    safety_backup: bool = True,
    restart: bool = True,
    actor: str = "panel",
) -> dict[str, Any]:
    global _RESTORE_THREAD
    with _lock:
        if _restore_thread_alive():
            return {"ok": False, "error": "یک عملیات ریستور در حال اجراست"}
        st = resolve_stale_restore_status()
        if st.get("state") == "running":
            return {"ok": False, "error": "یک عملیات ریستور در حال اجراست"}
        if st.get("awaiting_restart"):
            return {
                "ok": False,
                "error": "ریستور قبلی در انتظار راه‌اندازی مجدد است. تا پایان صبر کنید یا سرویس را دستی ری‌استارت کنید.",
                "status": st,
            }
        if restore_pending():
            return {"ok": False, "error": PENDING_RESTORE_MESSAGE, "status": st}
        _replace_restore_status(
            {
                "state": "running",
                "percent": 0,
                "step_key": "",
                "step": "",
                "message": "شروع ریستور…",
                "started_at": _now_iso(),
                "finished_at": None,
                "actor": actor,
                "source": str(zip_path),
                "safety_id": None,
                "error": None,
                "awaiting_restart": False,
                "restart_required": False,
                "pre_boot_id": None,
            }
        )
        _RESTORE_THREAD = threading.Thread(
            target=_do_restore_thread,
            args=(zip_path,),
            kwargs={
                "restore_env": restore_env,
                "safety_backup": safety_backup,
                "restart": restart,
                "actor": actor,
            },
            name="backup-restore",
            daemon=True,
        )
        _RESTORE_THREAD.start()
    return {"ok": True, "status": read_restore_status()}


def _write_restore_notice(warnings: list[str]) -> None:
    notice = RESTORE_NOTICE_FILE
    if not warnings:
        notice.unlink(missing_ok=True)
        return
    write_private_file(notice, json.dumps({"at": _now_iso(), "warnings": warnings}, ensure_ascii=False))


def read_restore_notice() -> list[str]:
    """Warnings from the last restore, for a week after it."""
    try:
        data = json.loads(RESTORE_NOTICE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    age = _restore_age_seconds(data.get("at") if isinstance(data, dict) else None)
    if age is None or age > RESTORE_NOTICE_MAX_AGE_SEC:
        return []
    return [str(item) for item in data.get("warnings") or [] if str(item).strip()]


def _restore_paths() -> RestorePaths:
    return RestorePaths(data_dir=DATA_DIR, root_dir=ROOT_DIR, backup_dir=BACKUP_DIR)


def restore_paths() -> RestorePaths:
    """Where a restore reads and writes: the data, install and backup folders."""
    return _restore_paths()


def _safety_backup_maker(zip_path: Path, actor: str) -> Callable[[], dict[str, Any]]:
    def make() -> dict[str, Any]:
        return create_backup(
            note=f"safety before restore from {zip_path.name}", include_env=True, created_by=f"safety:{actor}",
        )

    return make


def _schedule_restart_after_restore(result: dict[str, Any], *, actor: str, zip_path: Path) -> None:
    from app.services.service_control import schedule_panel_restart  # deferred: service_control imports backup

    result["restart_scheduled"] = schedule_panel_restart(delay_sec=2.0, reason="backup restore")
    common = {"actor": actor, "safety_id": result.get("safety_id"), "source": str(zip_path)}
    if result["restart_scheduled"]:
        _finish_restore_ok(
            "ریستور انجام شد — سرویس در حال راه‌اندازی مجدد است. "
            "ممکن است چند دقیقه طول بکشد؛ از صفحه خارج نشوید و رفرش نکنید. "
            "صفحه به‌صورت خودکار تازه می‌شود.",
            awaiting_restart=True,
            **common,
        )
        return
    # Data restored but auto-restart unavailable — do not claim clean success. Customers are not
    # held until someone restarts by hand; the next start still confirms (or rolls back) the restore.
    open_gate()
    _finish_restore_ok(
        "ریستور داده انجام شد؛ ریستارت خودکار ممکن نشد. یک‌بار روی سرور: sudo systemctl restart pgclockbot",
        restart_required=True,
        **common,
    )
    result["restart_required"] = True


def _refusal(zip_path: Path) -> tuple[str | None, dict[str, Any] | None]:
    """Why the archive cannot be restored here (None when it can), and its manifest."""
    ok, err, manifest = validate_backup_archive(zip_path)
    if ok and manifest:
        try:
            ensure_backup_not_newer(manifest)
        except BackupRestoreRefused as exc:
            return str(exc), None
        return None, manifest
    return err or "بکاپ نامعتبر", None


def _schedule_rollback_retry() -> None:
    """A rollback that did not finish is retried by the next start; ask for that start now."""
    from app.services.service_control import schedule_panel_restart  # deferred: service_control imports backup

    if not schedule_panel_restart(delay_sec=2.0, reason="restore rollback retry"):
        log.error("restore rollback must be retried, but no restart could be scheduled")


def restore_backup(
    zip_path: Path,
    *,
    restore_env: bool = True,
    safety_backup: bool = True,
    restart: bool = True,
    actor: str = "panel",
) -> dict[str, Any]:
    """Restore a backup archive completely or leave everything as it was (see ``backup_restore``).

    A restore that fails after the database changed is rolled back to the safety backup by itself.
    With ``restart`` the service restarts afterwards and confirms the restore once it is up.
    """
    refusal, manifest = _refusal(zip_path)
    if refusal or not manifest:
        _finish_restore_error(refusal or "بکاپ نامعتبر", actor=actor, source=str(zip_path), stage_key="validate")
        return {"ok": False, "error": refusal}
    if restore_pending():
        _finish_restore_error(PENDING_RESTORE_MESSAGE, actor=actor, source=str(zip_path), stage_key="validate")
        return {"ok": False, "error": PENDING_RESTORE_MESSAGE}

    with _lock:
        _set_restore_step("validate", "در حال بررسی بکاپ…", actor=actor, source=str(zip_path))
        _set_restore_status({"started_at": _now_iso()})

        def report(step: str, **extra: Any) -> None:
            _set_restore_step(step, actor=actor, **extra)

        request = RestoreRequest(zip_path=zip_path, manifest=manifest, restore_env=restore_env, actor=actor)
        try:
            outcome = run_restore(
                request, _restore_paths(), report=report,
                safety_backup=_safety_backup_maker(zip_path, actor) if safety_backup else None,
            )
        except Exception as e:  # noqa: BLE001 - run_restore already undid what it changed
            message = _restore_error_text(e)
            log.warning("restore_backup failed", exc_info=True)
            _finish_restore_error(message, actor=actor)
            if isinstance(e, RestoreRollbackFailed):
                _schedule_rollback_retry()
            return {"ok": False, "error": message}

        _write_restore_notice(outcome.warnings)
        result: dict[str, Any] = {
            "ok": True,
            "warnings": outcome.warnings,
            "message": "ریستور انجام شد",
            "safety_id": outcome.safety_id,
            "app_version_in_backup": manifest.get("app_version"),
            "include_env_restored": outcome.env_restored,
            "web_secret_adopted": outcome.secret_adopted,
            "restart_scheduled": False,
        }
        if restart:
            _schedule_restart_after_restore(result, actor=actor, zip_path=zip_path)
            return result
        # Without a restart this process keeps running on the restored data now.
        from app.services.restore_recovery import confirm_restore_boot  # deferred: recovery imports backup

        confirm_restore_boot()
        open_gate()
        _finish_restore_ok("ریستور موفق", actor=actor, safety_id=outcome.safety_id, source=str(zip_path))
        return result


MAX_UPLOAD_BYTES = 500 * 1024 * 1024
MIN_UPLOAD_BYTES = 64
UPLOAD_TOO_SMALL_MESSAGE = "فایل خالی یا خیلی کوچک است"
UPLOAD_TOO_LARGE_MESSAGE = "حجم بکاپ بیش از حد مجاز است (۵۰۰ مگابایت)"


def new_upload_temp_path() -> Path:
    """A private place in the backups folder to receive an upload, so keeping it is a rename."""
    ensure_backup_dir()
    return BACKUP_DIR / f".upload-{uuid4().hex}.part"


def save_uploaded_backup_file(
    received: Path, *, filename: str = "", passphrases: Sequence[str] = ()
) -> dict[str, Any]:
    """Validate a received archive and keep it among the backups; ``received`` is moved or deleted.

    An encrypted archive is opened with the first of ``passphrases`` that fits; ``needs_passphrase`` in the
    answer says that none did.
    """
    try:
        size = received.stat().st_size
        if size < MIN_UPLOAD_BYTES or size > MAX_UPLOAD_BYTES:
            return {"ok": False, "error": UPLOAD_TOO_SMALL_MESSAGE if size < MIN_UPLOAD_BYTES else UPLOAD_TOO_LARGE_MESSAGE}
        try:
            open_received(received, passphrases)
        except BackupPassphraseError as exc:
            return {"ok": False, "error": str(exc), "needs_passphrase": True}
        ensure_backup_dir()
        backup_id = f"upload-{_utcnow_stamp()}-{uuid4().hex[:8]}"
        dest = BACKUP_DIR / f"{BACKUP_PREFIX}{backup_id}.zip"
        # An uploaded archive may carry .env; it is never readable by other users of the server.
        received.chmod(0o600)
        received.replace(dest)
    finally:
        received.unlink(missing_ok=True)

    ok, err, manifest = validate_backup_archive(dest)
    if not ok:
        dest.unlink(missing_ok=True)
        return {"ok": False, "error": err}

    sidecar = dest.with_suffix(".json")
    meta = dict(manifest or {})
    meta["archive_sha256"] = _sha256_file(dest)
    meta["archive_size"] = dest.stat().st_size
    meta["uploaded_as"] = (filename or "")[:120]
    meta["uploaded_at"] = _now_iso()
    write_private_file(sidecar, json.dumps(meta, ensure_ascii=False, indent=2))
    _prune_old_backups()
    return {
        "ok": True,
        "id": backup_id,
        "filename": dest.name,
        "path": str(dest),
        "size": dest.stat().st_size,
        "size_human": _human_size(dest.stat().st_size),
        "app_version": meta.get("app_version"),
        "include_env": bool(meta.get("include_env")),
    }


def save_uploaded_backup(
    content: bytes, *, filename: str = "", passphrases: Sequence[str] = ()
) -> dict[str, Any]:
    """Store an uploaded zip held in memory (bot uploads are small) after validation."""
    if not content or len(content) < MIN_UPLOAD_BYTES:
        return {"ok": False, "error": UPLOAD_TOO_SMALL_MESSAGE}
    if len(content) > MAX_UPLOAD_BYTES:
        return {"ok": False, "error": UPLOAD_TOO_LARGE_MESSAGE}
    received = new_upload_temp_path()
    write_private_bytes(received, content)
    return save_uploaded_backup_file(received, filename=filename, passphrases=passphrases)


def _human_size(n: int) -> str:
    from app.services.formatting import format_bytes

    return format_bytes(n, precision=1)
