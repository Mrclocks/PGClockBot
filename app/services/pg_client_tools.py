"""Install the PostgreSQL client a backup needs, so a restore on an older server just works.

A dump made by a newer ``pg_dump`` cannot be read by an older ``pg_restore``. A fresh server often
has its distribution's older PostgreSQL, so the restore installs the matching client (only the
client: the database server itself is never upgraded) from the official PostgreSQL apt repository
through the constrained root helper (``scripts/pgclockbot-ctl install-pg-client``).
"""

from __future__ import annotations

import logging
import os
import subprocess
from typing import Any

from app.services.backup_postgres import BackupDatabaseError
from app.services.service_control import HELPER_INSTALL_PATH, ensure_restart_helper, helper_capabilities

logger = logging.getLogger(__name__)

# Read by every older archive format; used when a backup does not say which client wrote it.
NEWEST_CLIENT_MAJOR = 18
MIN_CLIENT_MAJOR = 12
MAX_CLIENT_MAJOR = 25
INSTALL_TIMEOUT_SEC = 900
CAPABILITY = "pg-client"

HELPER_MISSING_MESSAGE = (
    "این بکاپ با PostgreSQL نسخهٔ {major} ساخته شده و ابزار آن روی سرور نیست؛ نصب خودکار ممکن نشد "
    "چون سرویس اجازهٔ اجرای دستورهای مدیریتی سرور را ندارد. از منوی اسکریپت روی سرور ریستور کنید."
)
INSTALL_FAILED_MESSAGE = (
    "نصب خودکار ابزار PostgreSQL نسخهٔ {major} ناموفق بود؛ اتصال سرور به اینترنت را بررسی کنید. "
    "جزئیات در لاگ سرور ثبت شد."
)


def client_major_for(manifest: dict[str, Any]) -> int:
    """The client version a backup needs: the one that wrote it, or the newest when unknown."""
    raw = manifest.get("pg_dump_major")
    if isinstance(raw, bool):
        return NEWEST_CLIENT_MAJOR
    try:
        major = int(raw)
    except (TypeError, ValueError):
        return NEWEST_CLIENT_MAJOR
    return major if MIN_CLIENT_MAJOR <= major <= MAX_CLIENT_MAJOR else NEWEST_CLIENT_MAJOR


def _helper_command(major: int) -> list[str] | None:
    if os.geteuid() == 0 and HELPER_INSTALL_PATH.is_file():
        return [str(HELPER_INSTALL_PATH), "install-pg-client", str(major)]
    ensure_restart_helper()
    if CAPABILITY not in helper_capabilities():
        return None
    return ["sudo", "-n", str(HELPER_INSTALL_PATH), "install-pg-client", str(major)]


def install_pg_client(major: int) -> None:
    """Install ``postgresql-client-<major>``; raises ``BackupDatabaseError`` with a safe message. Blocking."""
    if not MIN_CLIENT_MAJOR <= int(major) <= MAX_CLIENT_MAJOR:
        raise BackupDatabaseError(INSTALL_FAILED_MESSAGE.format(major=major))
    cmd = _helper_command(int(major))
    if cmd is None:
        raise BackupDatabaseError(HELPER_MISSING_MESSAGE.format(major=major))
    logger.info("installing postgresql-client-%s for a restore", major)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=INSTALL_TIMEOUT_SEC, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("postgresql client install could not run", exc_info=True)
        raise BackupDatabaseError(INSTALL_FAILED_MESSAGE.format(major=major)) from exc
    if proc.returncode != 0:
        logger.warning("postgresql client install failed code=%s: %s", proc.returncode,
                       (proc.stderr or proc.stdout or "")[-2000:])
        raise BackupDatabaseError(INSTALL_FAILED_MESSAGE.format(major=major))
