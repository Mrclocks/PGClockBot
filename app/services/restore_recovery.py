"""Finish or undo a restore when the service starts.

``recover_interrupted_restore`` runs before the database is opened. A restore cut off before it
changed anything is discarded; one cut off while applying is rolled back to its safety backup; a
completed restore counts the starts it took, and when the restored data keeps the service from
starting it is rolled back as well. ``confirm_restore_boot`` runs once startup finished and drops
the copies kept for undo.
"""

from __future__ import annotations

import logging

from app.services import backup as backup_mod
from app.services.restore_files import discard_staged, undo_swap
from app.services.restore_journal import (
    MAX_BOOT_ATTEMPTS,
    MAX_ROLLBACK_ATTEMPTS,
    PHASE_COMMITTED,
    PHASE_PREPARED,
    RestoreJournal,
    RollbackImpossible,
    clear_journal,
    finalize_files,
    load_journal,
    remove_work_dir,
    roll_back,
    save_journal,
)
from app.services.restore_review import undo_review

logger = logging.getLogger(__name__)

INTERRUPTED_UNCHANGED_MESSAGE = "ریستور قبلی پیش از هر تغییری قطع شد؛ هیچ چیزی تغییر نکرد. دوباره ریستور کنید."
INTERRUPTED_ROLLED_BACK_MESSAGE = "ریستور قبلی نیمه‌کاره قطع شد و همه‌چیز خودکار به حالت قبل از ریستور برگشت."
BOOT_FAILED_ROLLED_BACK_MESSAGE = (
    "سرویس با داده‌های بکاپ بالا نیامد؛ همه‌چیز خودکار به حالت قبل از ریستور برگشت. جزئیات در لاگ سرور ثبت شد."
)
ROLLBACK_GAVE_UP_MESSAGE = (
    "بازگشت خودکار به بکاپ ایمنی چند بار ناموفق بود؛ بکاپ ایمنی {safety} در فهرست بکاپ‌ها هست و "
    "جزئیات در لاگ سرور ثبت شد."
)
NO_SAFETY_MESSAGE = "ریستور قبلی نیمه‌کاره قطع شد و بکاپ ایمنی نداشت؛ فایل‌ها به حالت قبل برگشتند."


def _touches_env(journal: RestoreJournal) -> bool:
    return any(swap.target.endswith("/.env") for swap in journal.swaps)


def _discard(journal: RestoreJournal) -> None:
    discard_staged(journal.swaps)
    remove_work_dir(journal)
    clear_journal(backup_mod.DATA_DIR)


def _roll_back_at_boot(journal: RestoreJournal, message: str) -> bool:
    """Roll back; True when the restart that follows must reload the previous .env."""
    if journal.rollback_attempts >= MAX_ROLLBACK_ATTEMPTS:
        logger.critical("restore rollback gave up after %s attempts", journal.rollback_attempts)
        # Cleared so the admin can restore the safety backup by hand; nothing would retry anyway.
        _discard(journal)
        backup_mod._finish_restore_error(ROLLBACK_GAVE_UP_MESSAGE.format(safety=journal.safety_id or "—"))
        return False
    journal.rollback_attempts += 1
    save_journal(backup_mod.DATA_DIR, journal)
    try:
        roll_back(journal)
    except RollbackImpossible:
        for swap in reversed(journal.swaps):
            undo_swap(swap)
        _discard(journal)
        backup_mod._finish_restore_error(NO_SAFETY_MESSAGE)
        return _touches_env(journal)
    except Exception:  # noqa: BLE001 - the journal stays; the next start tries again
        logger.exception("rollback of an interrupted restore failed (attempt %s)", journal.rollback_attempts)
        return True
    undo_review(journal.restore_id, data_dir=backup_mod.DATA_DIR)
    _discard(journal)
    backup_mod._finish_restore_error(message, safety_id=journal.safety_id)
    logger.warning("restore %s rolled back at start", journal.restore_id)
    return _touches_env(journal)


def recover_interrupted_restore() -> bool:
    """Act on a restore journal left by an earlier run; True when the service must restart again."""
    journal = load_journal(backup_mod.DATA_DIR)
    if journal is None:
        return False
    if journal.phase == PHASE_PREPARED:
        _discard(journal)
        backup_mod._finish_restore_error(INTERRUPTED_UNCHANGED_MESSAGE)
        return False
    if journal.phase == PHASE_COMMITTED:
        journal.boot_attempts += 1
        save_journal(backup_mod.DATA_DIR, journal)
        if journal.boot_attempts <= MAX_BOOT_ATTEMPTS:
            logger.info("starting on restored data (attempt %s of %s)", journal.boot_attempts, MAX_BOOT_ATTEMPTS)
            return False
        return _roll_back_at_boot(journal, BOOT_FAILED_ROLLED_BACK_MESSAGE)
    return _roll_back_at_boot(journal, INTERRUPTED_ROLLED_BACK_MESSAGE)


def confirm_restore_boot() -> None:
    """The service is up on the restored data: drop what was kept for undo."""
    journal = load_journal(backup_mod.DATA_DIR)
    if journal is None or journal.phase != PHASE_COMMITTED:
        return
    finalize_files(journal)
    remove_work_dir(journal)
    clear_journal(backup_mod.DATA_DIR)
    logger.info("restore %s confirmed after start", journal.restore_id)
