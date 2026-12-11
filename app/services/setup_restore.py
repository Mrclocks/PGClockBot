"""Restoring a backup from the first-run wizard instead of setting the panel up by hand.

The wizard starts the same restore as the web panel (safety backup, restart, automatic rollback) and leaves a
marker. The restore replaces the panel login and, with .env, the bot token, so once the restored panel has
booted the wizard is finished for the operator: the next wizard request completes setup and hands out the login
link. A failed restore rolls back to the empty install and drops the marker, so the wizard simply continues.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import DATA_DIR
from app.runtime import BOOT_ID
from app.services.backup import (
    RESTORE_CONFIRM_PHRASE,
    get_backup_path,
    resolve_stale_restore_status,
    start_restore_async,
)
from app.services.backup_env import write_private_file
from app.services.restore_preflight import Preflight, preflight
from app.services.setup_wizard import (
    detect_server_ip,
    has_login_and_bot,
    mark_setup_complete,
    setup_finish_login_url,
)

logger = logging.getLogger(__name__)

MARKER = DATA_DIR / "setup_restore.json"
ACTOR = "setup-wizard"


class WizardRestoreRefused(ValueError):
    """A wizard restore that cannot start; the message is safe to show as it is."""


@dataclass(slots=True)
class WizardFinish:
    # Where the operator goes next: the login page, or the wizard when the backup lacked the bot settings.
    target: str
    complete: bool


def check_backup(backup_id: str) -> Preflight | None:
    """The restore check of an uploaded backup; None when the id names no backup. Blocking: run in a thread."""
    path = get_backup_path(backup_id)
    if path is None:
        return None
    return preflight(path, server_ip=detect_server_ip)


def _read_marker() -> dict[str, Any] | None:
    try:
        data = json.loads(MARKER.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.warning("setup restore marker unreadable; dropping it", exc_info=True)
        _drop_marker()
        return None
    return data if isinstance(data, dict) else None


def _drop_marker() -> None:
    try:
        MARKER.unlink(missing_ok=True)
    except OSError:
        logger.warning("setup restore marker could not be removed", exc_info=True)


def restore_in_progress() -> bool:
    status = resolve_stale_restore_status()
    return status.get("state") == "running" or bool(status.get("awaiting_restart"))


def start_wizard_restore(backup_id: str, *, restore_env: bool, confirm_phrase: str) -> dict[str, Any]:
    """Check the backup again on the server, then start the restore. Blocking: run in a thread."""
    if (confirm_phrase or "").strip() != RESTORE_CONFIRM_PHRASE:
        raise WizardRestoreRefused(f"برای شروع ریستور باید «{RESTORE_CONFIRM_PHRASE}» را بنویسید.")
    path: Path | None = get_backup_path(backup_id)
    if path is None:
        raise WizardRestoreRefused("فایل بکاپ پیدا نشد؛ دوباره آپلود کنید.")
    report = preflight(path, server_ip=detect_server_ip)
    if not report.can_restore:
        raise WizardRestoreRefused("این بکاپ روی این نصب قابل ریستور نیست؛ نتیجهٔ بررسی را ببینید.")
    write_private_file(MARKER, json.dumps({"boot_id": BOOT_ID, "backup": path.name}))
    result = start_restore_async(path, restore_env=restore_env, safety_backup=True, restart=True, actor=ACTOR)
    if not result.get("ok"):
        _drop_marker()
        raise WizardRestoreRefused(str(result.get("error") or "شروع ریستور ممکن نشد."))
    return result


def finish_wizard_restore() -> WizardFinish | None:
    """After the restored panel booted: complete setup, or send the operator back to the wizard.

    None while there is nothing to finish (no wizard restore, or it is still running in this process).
    """
    marker = _read_marker()
    if marker is None or restore_in_progress():
        return None
    if resolve_stale_restore_status().get("state") == "error":
        # Rolled back to the empty install; the restore page shows why and the wizard stays open.
        _drop_marker()
        return None
    if str(marker.get("boot_id") or "") == BOOT_ID:
        return None
    _drop_marker()
    if not has_login_and_bot():
        return WizardFinish(target="/setup?step=2", complete=False)
    mark_setup_complete()
    return WizardFinish(target=setup_finish_login_url(), complete=True)
