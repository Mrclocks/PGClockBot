"""Put the previous commit back when the code from a panel update keeps crashing before the app starts.

The update checks that the new code imports before it restarts the service, but a version can still fail
on the real server (its ``.env``, its environment). systemd then restarts it forever. The update leaves a
marker with the previous commit; every boot counts itself in it and app startup removes it. A boot that
finds the count past the limit restores the previous commit and starts again on it.

Only failures before the app starts count: once startup begins, a crash is usually the database or the
network, and undoing a good update for those would be wrong. This module runs before the app is imported,
so it uses the standard library only.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

BOOT_MARKER_NAME = "update_boot.json"
MAX_FAILED_BOOTS = 3
GIT_TIMEOUT_SEC = 120
# The marker's commit goes to `git reset`; anything but a hash could be read as an option.
_COMMIT_HASH = re.compile(r"[0-9a-f]{7,64}")
ROLLED_BACK_MESSAGE = (
    "نسخهٔ جدید روی این سرور بالا نیامد و کد قبلی خودکار برگردانده شد؛ پنل با نسخهٔ قبلی کار می‌کند. "
    "جزئیات خطا در journalctl -u pgclockbot است."
)
_DEFAULT_ROOT = Path(__file__).resolve().parents[2]


def _marker(root: Path) -> Path:
    return root / "data" / BOOT_MARKER_NAME


def _read_marker(path: Path) -> dict[str, object] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.warning("unreadable update boot marker; ignoring it", exc_info=True)
        return None
    return data if isinstance(data, dict) else None


def _record_rollback(root: Path) -> None:
    """Show the rollback on the update page; the page reads this file."""
    status_path = root / "data" / "panel_update.json"
    try:
        status = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status = {}
    status = status if isinstance(status, dict) else {}
    status.update(state="error", awaiting_restart=False, restart_required=False, message=ROLLED_BACK_MESSAGE,
                  error=ROLLED_BACK_MESSAGE, finished_at=datetime.now(timezone.utc).isoformat())
    tmp = status_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(status_path)


def _restore(root: Path, previous_head: str) -> bool:
    try:
        done = subprocess.run(["git", "reset", "--hard", previous_head], cwd=root, capture_output=True,
                              text=True, timeout=GIT_TIMEOUT_SEC)
    except (OSError, subprocess.TimeoutExpired):
        logger.warning("could not run git to restore the previous commit", exc_info=True)
        return False
    if done.returncode != 0:
        logger.warning("git reset to %s failed: %s", previous_head, (done.stderr or "").strip()[-300:])
    return done.returncode == 0


def check_boot(root: Path = _DEFAULT_ROOT) -> bool:
    """Count this boot; True when the previous commit was restored and the process must start again."""
    marker = _marker(root)
    data = _read_marker(marker)
    if data is None:
        return False
    previous_head = str(data.get("previous_head") or "")
    if not _COMMIT_HASH.fullmatch(previous_head):
        marker.unlink(missing_ok=True)
        return False
    counted = data.get("boots")
    boots = (counted if isinstance(counted, int) and not isinstance(counted, bool) else 0) + 1
    if boots <= MAX_FAILED_BOOTS:
        marker.write_text(json.dumps({**data, "boots": boots}), encoding="utf-8")
        return False
    restored = _restore(root, previous_head)
    marker.unlink(missing_ok=True)
    if restored:
        logger.error("the updated code failed %s boots before starting; restored %s", boots - 1, previous_head)
        try:
            _record_rollback(root)
        except OSError:
            logger.warning("could not record the rollback on the update page", exc_info=True)
    return restored


def guard_boot(root: Path = _DEFAULT_ROOT) -> None:
    """Run first in ``run.py``; restarts the process on the previous commit after a rollback."""
    try:
        rolled_back = check_boot(root)
    except OSError:
        logger.warning("update boot guard skipped", exc_info=True)
        return
    if rolled_back:
        os.execv(sys.executable, [sys.executable, *sys.argv])


def confirm_update_boot(root: Path = _DEFAULT_ROOT) -> None:
    """The updated code got as far as app startup; later crashes are not the update's to undo."""
    _marker(root).unlink(missing_ok=True)
