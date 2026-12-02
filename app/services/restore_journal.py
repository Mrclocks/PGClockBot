"""The on-disk record of a running restore, and the rollback that undoes one.

A restore writes this journal before it changes anything live and updates it as it goes, so a
restore that is cut off (crash, power loss, a failed start of the restored service) can be undone
on the next start. Phases:

* ``prepared``: archive extracted and files staged; nothing live has changed.
* ``applying``: the database and files may have changed; undo means restoring the safety backup.
* ``committed``: everything applied; waiting for the restored service to start successfully.
* ``rollback_failed``: an automatic rollback did not finish; the next start tries again.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.db.alembic_runner import upgrade_head
from app.services.backup_env import write_private_file
from app.services.backup_postgres import restore_database
from app.services.backup_sql_stream import valid_row_counts
from app.services.restore_files import FileSwap, discard_staged, finalize_swap, undo_swap

logger = logging.getLogger(__name__)

JOURNAL_FILE_NAME = "backup_restore_journal.json"
PHASE_PREPARED = "prepared"
PHASE_APPLYING = "applying"
PHASE_COMMITTED = "committed"
PHASE_ROLLBACK_FAILED = "rollback_failed"
# Starts of the restored service that may fail before the restore is undone.
MAX_BOOT_ATTEMPTS = 3
MAX_ROLLBACK_ATTEMPTS = 3
SAFETY_DUMP_MEMBER = "data/postgres.dump"
SAFETY_MANIFEST_MEMBER = "manifest.json"


class RollbackImpossible(RuntimeError):
    """The database may have changed and there is no safety backup to bring it back."""


@dataclass(slots=True)
class RestoreJournal:
    restore_id: str
    phase: str
    work_dir: str
    source: str
    actor: str
    started_at: str
    safety_path: str | None = None
    safety_id: str | None = None
    swaps: list[FileSwap] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    boot_attempts: int = 0
    rollback_attempts: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "restore_id": self.restore_id,
            "phase": self.phase,
            "work_dir": self.work_dir,
            "source": self.source,
            "actor": self.actor,
            "started_at": self.started_at,
            "safety_path": self.safety_path,
            "safety_id": self.safety_id,
            "swaps": [swap.to_dict() for swap in self.swaps],
            "warnings": list(self.warnings),
            "boot_attempts": self.boot_attempts,
            "rollback_attempts": self.rollback_attempts,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RestoreJournal:
        return cls(
            restore_id=str(data["restore_id"]),
            phase=str(data["phase"]),
            work_dir=str(data["work_dir"]),
            source=str(data.get("source") or ""),
            actor=str(data.get("actor") or ""),
            started_at=str(data.get("started_at") or ""),
            safety_path=data.get("safety_path") or None,
            safety_id=data.get("safety_id") or None,
            swaps=[FileSwap.from_dict(item) for item in data.get("swaps") or []],
            warnings=[str(item) for item in data.get("warnings") or []],
            boot_attempts=int(data.get("boot_attempts") or 0),
            rollback_attempts=int(data.get("rollback_attempts") or 0),
        )


def journal_path(data_dir: Path) -> Path:
    return data_dir / JOURNAL_FILE_NAME


def claim_journal(data_dir: Path, journal: RestoreJournal) -> bool:
    """Create the journal only if none exists; False when another restore holds it (any process)."""
    path = journal_path(data_dir)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(journal.to_dict(), ensure_ascii=False, indent=2))
    return True


def save_journal(data_dir: Path, journal: RestoreJournal) -> None:
    write_private_file(journal_path(data_dir), json.dumps(journal.to_dict(), ensure_ascii=False, indent=2))


def load_journal(data_dir: Path) -> RestoreJournal | None:
    path = journal_path(data_dir)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        return RestoreJournal.from_dict(json.loads(raw))
    except (ValueError, KeyError, TypeError):
        # Kept for the operator; a journal that cannot be read cannot be acted on safely.
        logger.error("restore journal is unreadable; moved aside as %s.corrupt", path.name)
        path.replace(path.with_suffix(".corrupt"))
        return None


def clear_journal(data_dir: Path) -> None:
    journal_path(data_dir).unlink(missing_ok=True)


def remove_work_dir(journal: RestoreJournal) -> None:
    shutil.rmtree(journal.work_dir, ignore_errors=True)


def finalize_files(journal: RestoreJournal) -> None:
    """Drop the copies kept for undo once the restore is known to be good."""
    for swap in journal.swaps:
        finalize_swap(swap)


def _extract_safety(safety_zip: Path, work_dir: Path) -> tuple[Path, dict[str, int]]:
    work_dir.mkdir(parents=True, exist_ok=True)
    dump_path = work_dir / "rollback.dump"
    with zipfile.ZipFile(safety_zip) as archive:
        with archive.open(SAFETY_DUMP_MEMBER) as member, dump_path.open("wb") as out:
            shutil.copyfileobj(member, out, length=1024 * 1024)
        manifest = json.loads(archive.read(SAFETY_MANIFEST_MEMBER).decode("utf-8"))
    rows = valid_row_counts(manifest.get("table_rows") if isinstance(manifest, dict) else None)
    return dump_path, rows


def restore_safety_database(journal: RestoreJournal) -> None:
    """Put the database back as the safety backup recorded it, at the current schema."""
    if not journal.safety_path or not Path(journal.safety_path).is_file():
        raise RollbackImpossible("no safety backup for this restore")
    dump_path, rows = _extract_safety(Path(journal.safety_path), Path(journal.work_dir))
    try:
        restore_database(dump_path, table_rows=rows or None)
    finally:
        dump_path.unlink(missing_ok=True)
    upgrade_head(get_settings().database_url)


def roll_back(journal: RestoreJournal) -> None:
    """Undo every applied file swap and, when the database may have changed, restore the safety backup."""
    for swap in reversed(journal.swaps):
        undo_swap(swap)
    discard_staged(journal.swaps)
    if journal.phase != PHASE_PREPARED:
        restore_safety_database(journal)
