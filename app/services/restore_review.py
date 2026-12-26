"""Holds sales and background work after a restore until the bot and the panel are known to agree.

A backup is older than the panel. Work started on it at once would cut representatives who renewed
since, sell from admins that no longer exist and deliver paid periods twice. A finished restore
therefore leaves a review file. While it exists, jobs that act on money, volume or the panel skip
their run, bots answer with a short notice and the web opens only what is needed to look and decide.
``restore_review_run`` compares both sides; without a question for the owner it ends by itself.

The file, not memory, is the state: it survives restarts and the operator CLI can end it too.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app import config
from app.services.backup_env import write_private_file
from app.services.restore_gate import gate_closed

logger = logging.getLogger(__name__)

REVIEW_FILE_NAME = "restore_review.json"
REVIEW_PATH = "/restore-review"
REVIEW_JOB = "restore_review"
REVIEW_MESSAGE = "اطلاعات ربات تازه بازیابی شده و در حال بررسی است؛ کمی بعد دوباره امتحان کنید."
OWNER_REVIEW_MESSAGE = "بکاپ بازیابی شد. تا «بررسی بعد از بازیابی» را در پنل وب تمام نکنید، فروش و کارهای خودکار شروع نمی‌شود."
# Jobs that neither sell, bill, deliver nor write to the panel.
SAFE_JOBS = frozenset({
    REVIEW_JOB, "scheduled_backup", "connection_status", "pg_link_watchdog", "pg_node_alerts", "ssl_renewal",
    "webhook_watch", "start_watch", "crypto_rate_refresh", "bot_profile_photo", "bot_state_purge",
})
# What the owner needs to look, decide and repair the connection to the panel.
OPEN_PATHS = (
    REVIEW_PATH, "/login", "/logout", "/settings", "/setup", "/backup", "/update", "/help", "/health", "/static/", "/favicon",
    "/manifest", "/sw.js",
)


def review_path(data_dir: Path | None = None) -> Path:
    return (data_dir or config.DATA_DIR) / REVIEW_FILE_NAME


def review_waiting() -> bool:
    return review_path().exists()


def job_held(job_id: str) -> bool:
    """Whether a job must skip this run: a restore is running, or its result was not reviewed yet."""
    return gate_closed() or (job_id not in SAFE_JOBS and review_waiting())


def path_open_during_review(path: str) -> bool:
    return any(path == item or path.startswith(item if item.endswith("/") else item + "/") for item in OPEN_PATHS) or (
        path.startswith(("/favicon", "/manifest"))
    )


def start_review(facts: dict[str, Any] | None, *, restore_id: str, data_dir: Path) -> None:
    """Leave the review for the next start.

    A review still open keeps its facts, even when it has none: nothing was sold since, and what this
    restore replaced is only the backup before it, not live data.
    """
    previous = _read(data_dir)
    if previous is not None:
        facts = previous.get("facts")
    save_review({
        "started_at": datetime.now(timezone.utc).isoformat(), "restore_id": restore_id, "facts": facts,
        "previous": previous,
    }, data_dir=data_dir)
    logger.warning("restore review started: sales and background work wait for it")


def undo_review(restore_id: str, *, data_dir: Path) -> None:
    """The restore was rolled back: its review goes too, and an older one that was still open comes back."""
    review = _read(data_dir)
    if review is None or review.get("restore_id") != restore_id:
        return
    previous = review.get("previous")
    if previous is None:
        drop_review(data_dir)
    else:
        save_review(previous, data_dir=data_dir)


def read_review() -> dict[str, Any] | None:
    return _read(None)


def _read(data_dir: Path | None) -> dict[str, Any] | None:
    """The review in progress; an unreadable file still holds the work and only has nothing to tell."""
    try:
        data = json.loads(review_path(data_dir).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.warning("restore review file is unreadable", exc_info=True)
        return {}
    return data if isinstance(data, dict) else {}


def save_review(data: dict[str, Any], *, data_dir: Path | None = None) -> None:
    write_private_file(review_path(data_dir), json.dumps(data, ensure_ascii=False))


def drop_review(data_dir: Path | None = None) -> None:
    review_path(data_dir).unlink(missing_ok=True)
