"""Replace restored files and folders by rename, so every change can be undone.

Each restored path is first copied next to its target (``.<name>.restore-new-<id>``), which is the
slow part and happens before anything live changes. Applying a swap is then two renames in the
same directory: the live path moves to ``.<name>.restore-old-<id>`` and the staged copy takes its
place. Undo reverses the renames, also after a crash between them, and the old copies are deleted
only once the restored service has started successfully.
"""

from __future__ import annotations

import logging
import os
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app.services.backup_env import write_private_bytes

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class FileSwap:
    """One path to replace. ``staged`` None means the path must not exist after the restore."""

    target: str
    previous: str
    staged: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FileSwap:
        staged = data.get("staged")
        return cls(target=str(data["target"]), previous=str(data["previous"]), staged=str(staged) if staged else None)


def _side_path(target: Path, kind: str, restore_id: str) -> Path:
    return target.with_name(f".{target.name}.restore-{kind}-{restore_id}")


def _exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif _exists(path):
        path.unlink()


def _new_swap(target: Path, restore_id: str, *, staged: bool) -> FileSwap:
    staged_path = _side_path(target, "new", restore_id)
    _remove(staged_path)
    return FileSwap(
        target=str(target),
        previous=str(_side_path(target, "old", restore_id)),
        staged=str(staged_path) if staged else None,
    )


def stage_copy(source: Path, target: Path, restore_id: str) -> FileSwap:
    """Copy a restored file or folder next to its target; private files stay 0600."""
    swap = _new_swap(target, restore_id, staged=True)
    staged = Path(str(swap.staged))
    if source.is_dir():
        shutil.copytree(source, staged)
    else:
        shutil.copy2(source, staged)
        staged.chmod(0o600)
    return swap


def stage_bytes(content: bytes, target: Path, restore_id: str) -> FileSwap:
    swap = _new_swap(target, restore_id, staged=True)
    write_private_bytes(Path(str(swap.staged)), content)
    return swap


def stage_empty_dir(target: Path, restore_id: str) -> FileSwap:
    swap = _new_swap(target, restore_id, staged=True)
    Path(str(swap.staged)).mkdir(parents=True)
    return swap


def stage_absent(target: Path, restore_id: str) -> FileSwap:
    return _new_swap(target, restore_id, staged=False)


def _applied(swap: FileSwap) -> bool:
    """True once the swap moved anything; safe to ask after a crash between its renames."""
    if _exists(Path(swap.previous)):
        return True
    return swap.staged is not None and not _exists(Path(swap.staged))


def apply_swap(swap: FileSwap) -> None:
    target, previous = Path(swap.target), Path(swap.previous)
    staged = Path(swap.staged) if swap.staged else None
    if staged is not None and not _exists(staged):
        return  # already applied
    if _exists(target) and not _exists(previous):
        os.replace(target, previous)
    if staged is not None:
        os.replace(staged, target)


def undo_swap(swap: FileSwap) -> None:
    if not _applied(swap):
        return
    target, previous = Path(swap.target), Path(swap.previous)
    if swap.staged is not None or _exists(previous):
        _remove(target)
    if _exists(previous):
        os.replace(previous, target)


def finalize_swap(swap: FileSwap) -> None:
    """Delete what the swap kept for undo (and any staged copy that was never applied)."""
    for leftover in (swap.previous, swap.staged):
        if leftover:
            try:
                _remove(Path(leftover))
            except OSError:
                logger.warning("could not delete restore leftover %s", Path(leftover).name, exc_info=True)


def discard_staged(swaps: list[FileSwap]) -> None:
    """Remove staged copies of swaps that were never applied."""
    for swap in swaps:
        if swap.staged and not _applied(swap):
            try:
                _remove(Path(swap.staged))
            except OSError:
                logger.warning("could not delete staged copy %s", Path(swap.staged).name, exc_info=True)
