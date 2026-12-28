"""«تعمیر نصب»: install the version that is already installed again, after a full backup.

Files changed by hand or a half-finished update can leave the panel broken although it runs the newest code of
its channel. The repair runs the panel's own update (fetch the channel's code, reset the files, reinstall the
packages, restart) only when that update would install nothing newer, so it never upgrades by surprise; a newer
version belongs on the update page. A full backup comes first and the repair stops if it fails. All of it runs
in the background, one at a time, and refuses to start while an update or a restore runs. ``repair_progress``
reports how far it got, so the confirm dialog can show a progress bar until the panel restarts.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from app.py_compat import TIMEOUT_ERRORS
from app.services.backup import create_backup
from app.services.backup_postgres import BackupDatabaseError
from app.services.panel_update import start_update
from app.services.update_channel import get_update_channel, migration_preflight
from app.services.updates import check_github_update, local_version

logger = logging.getLogger(__name__)

CONFIRM_PHRASE = "تعمیر"
STEP_LABELS: dict[str, str] = {
    "check": "بررسی نسخهٔ کانال…",
    "backup": "گرفتن بکاپ کامل…",
    "update": "به آپدیت سپرده شد؛ پنل چند لحظهٔ دیگر دوباره روشن می‌شود",
}
NOT_DONE = "تعمیر نصب انجام نشد؛ جزئیات در لاگ سرور ثبت شد"
CHECK_TIMEOUT_SECONDS = 90
CHECK_TIMED_OUT = "بررسی نسخهٔ کانال بیش از حد طول کشید؛ کمی بعد دوباره امتحان کنید"
# Where each step starts on the progress bar; the panel's own update fills the rest, up to 100.
STEP_PERCENT: dict[str, int] = {"check": 5, "backup": 15, "update": 30}
UPDATE_SHARE = 0.7
RESTART_PERCENT = 97
RESTART_LABEL = "پنل دوباره راه‌اندازی می‌شود…"
UPDATE_FAILED = "نصب دوباره در میانه متوقف شد؛ جزئیات در صفحهٔ آپدیت"
DONE_LABEL = "تعمیر نصب تمام شد"


@dataclass(slots=True, frozen=True)
class RepairProgress:
    """What the progress bar shows: state is idle, running, done or error; phase is the repair step."""

    state: str
    percent: int
    label: str
    phase: str = ""


class RepairRefused(Exception):
    """A reason the repair stopped, already worded for the owner."""


@dataclass(slots=True)
class RepairRun:
    started_at: datetime
    step: str = "check"
    error: str | None = None
    finished_at: datetime | None = None


_task: asyncio.Task[None] | None = None
_last_run: RepairRun | None = None


def repair_running() -> bool:
    return _task is not None and not _task.done()


def last_repair() -> RepairRun | None:
    return _last_run


async def _assert_nothing_newer() -> None:
    channel = get_update_channel()
    info = await check_github_update(force=True, channel=channel)
    if not info.get("remote_version"):
        raise RepairRefused("نسخهٔ گیت‌هاب خوانده نشد؛ کمی بعد دوباره امتحان کنید")
    if info.get("update_available"):
        raise RepairRefused("نسخهٔ جدیدتری آماده است؛ آن را از صفحهٔ آپدیت نصب کنید")
    preflight = await migration_preflight(channel, force=True)
    if preflight.get("blocked"):
        raise RepairRefused(str(preflight.get("message") or "مایگریشن کانال با این دیتابیس سازگار نیست"))


async def _repair(run: RepairRun, created_by: str) -> None:
    try:
        try:
            await asyncio.wait_for(_assert_nothing_newer(), timeout=CHECK_TIMEOUT_SECONDS)
        except TIMEOUT_ERRORS:
            raise RepairRefused(CHECK_TIMED_OUT) from None
        run.step = "backup"
        await asyncio.to_thread(create_backup, note="پیش از تعمیر نصب", include_env=False, created_by=created_by)
        run.step = "update"
        started = await asyncio.to_thread(start_update, local_version())
        if not started.get("ok"):
            raise RepairRefused(str(started.get("error") or NOT_DONE))
    except RepairRefused as exc:
        run.error = str(exc)
    except BackupDatabaseError as exc:
        # Its message is already safe to show; the detail is in the log.
        run.error = f"بکاپ گرفته نشد و تعمیر شروع نشد: {exc}"
    except Exception:  # noqa: BLE001 - background task of last resort; the owner sees a safe message
        logger.exception("install repair failed at step=%s", run.step)
        run.error = NOT_DONE
    finally:
        run.finished_at = datetime.now(timezone.utc)


def start_repair(*, created_by: str) -> None:
    """Start the repair in the background; ValueError when one is already running."""
    global _task, _last_run
    if repair_running():
        raise ValueError("تعمیر نصب همین حالا در جریان است")
    _last_run = RepairRun(started_at=datetime.now(timezone.utc))
    _task = asyncio.create_task(_repair(_last_run, created_by), name="install-repair")


def repair_progress(update_status: dict[str, Any]) -> RepairProgress:
    """How far the repair of this process got; ``update_status`` is the panel update's status once handed over.

    A process that started no repair reports idle even while an update runs: that update is not a repair, and the
    process a repair restarted into is recognised by the browser from its new boot id.
    """
    run = _last_run
    if run is None:
        return RepairProgress("idle", 0, "")
    if run.error:
        return RepairProgress("error", STEP_PERCENT.get(run.step, 0), run.error, run.step)
    if run.step != "update":
        return RepairProgress("running", STEP_PERCENT[run.step], STEP_LABELS[run.step], run.step)
    return _update_progress(update_status)


def _update_progress(status: dict[str, Any]) -> RepairProgress:
    state = status.get("state")
    if status.get("awaiting_restart"):
        return RepairProgress("running", RESTART_PERCENT, RESTART_LABEL, "update")
    if state == "error" or status.get("restart_required"):
        return RepairProgress("error", STEP_PERCENT["update"], UPDATE_FAILED, "update")
    if state == "done":
        return RepairProgress("done", 100, DONE_LABEL, "update")
    if state != "running":
        return RepairProgress("running", STEP_PERCENT["update"], STEP_LABELS["update"], "update")
    update_percent = _bounded_percent(status.get("percent"))
    percent = STEP_PERCENT["update"] + round(update_percent * UPDATE_SHARE)
    step = str(status.get("step") or "").strip()
    label = f"نصب دوباره: {step}" if step else STEP_LABELS["update"]
    return RepairProgress("running", min(percent, RESTART_PERCENT), label, "update")


def _bounded_percent(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float) or value != value:
        return 0
    return max(0, min(100, int(value)))
