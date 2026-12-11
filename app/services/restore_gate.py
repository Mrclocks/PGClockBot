"""Holds customer traffic and background jobs while a backup restore replaces the database.

The bot, the web panel and the scheduler share one process. While a restore runs, a handler or job
that keeps a transaction open could deadlock with it or make it wait, and anything written between
the safety backup and the restore would be lost. The restore closes this gate first: scheduled
jobs skip their run, bot updates get a short "try again in a few minutes" answer and web requests
other than the restore's own progress page get a 503. The gate opens again when the restore fails
and rolls back; after a successful restore it stays closed until the service restarts.
"""

from __future__ import annotations

import logging
import threading

logger = logging.getLogger(__name__)

GATE_MESSAGE = "ربات در حال بازیابی اطلاعات است؛ چند دقیقه دیگر دوباره امتحان کنید."
# Paths the admin's restore progress page needs while the gate is closed.
OPEN_PATH_PREFIXES = ("/backup/status", "/setup/restore/status", "/health", "/static/", "/favicon")

_closed = threading.Event()


def close_gate() -> None:
    if not _closed.is_set():
        logger.warning("restore gate closed: customer traffic and jobs are held")
    _closed.set()


def open_gate() -> None:
    if _closed.is_set():
        logger.info("restore gate opened")
    _closed.clear()


def gate_closed() -> bool:
    return _closed.is_set()


def path_open_during_restore(path: str) -> bool:
    return path.startswith(OPEN_PATH_PREFIXES)
