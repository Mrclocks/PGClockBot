"""Nightly automatic backup: build, check, apply retention, deliver, and report problems.

The archive is built and checked in a worker thread; ``pg_dump`` can take
minutes and must not freeze the bot and the web panel meanwhile.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.backup import create_backup, validate_backup_archive
from app.services.backup_settings import prune_to_configured_retention
from app.services.backup_telegram import notify_backup_problem, send_backup
from app.services.users import get_setting, on, set_setting
from app.services.date_display import format_date

logger = logging.getLogger(__name__)

ENABLED_KEY = "backup_schedule_enabled"
HOUR_KEY = "backup_schedule_hour"
INCLUDE_ENV_KEY = "backup_include_env_scheduled"
LAST_OK_KEY = "backup_last_ok_at"
LAST_ATTEMPT_KEY = "backup_last_attempt_at"
VERIFY_KEY = "backup_last_verify_ok"
DEFAULT_HOUR = 3
# A little under an hour, so the half-hourly job tries again on every second tick.
RETRY_INTERVAL = timedelta(minutes=55)

FAILED_MESSAGE = (
    "⚠️ بکاپ خودکار PGClockBot ساخته نشد؛ تا موفق شدن، هر ساعت دوباره تلاش می‌شود. از وب‌پنل ← تنظیمات ← بکاپ یک بکاپ دستی بسازید "
    "و اگر دوباره خطا داد، لاگ سرور را بررسی کنید."
)
UNVERIFIED_MESSAGE = (
    "⚠️ بکاپ خودکار PGClockBot ساخته شد ولی بررسی سلامت آن رد شد؛ هر ساعت دوباره تلاش می‌شود. "
    "از وب‌پنل ← تنظیمات ← بکاپ یک بکاپ دستی بسازید."
)


def _scheduled_hour(raw: object) -> int:
    try:
        hour = int(str(raw).strip())
    except (TypeError, ValueError):
        return DEFAULT_HOUR
    return max(0, min(23, hour))


@dataclass(frozen=True, slots=True)
class _Due:
    # A failure of the same night was already reported; later tries stay quiet.
    is_retry: bool


async def _stored_time(session: AsyncSession, key: str) -> datetime | None:
    raw = (await get_setting(session, key, "")) or ""
    try:
        moment = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def nightly_backup_slot(values: Mapping[str, str | None], now: datetime) -> datetime | None:
    """Today's time of the nightly backup (UTC) from loaded settings, or None while it is off."""
    if not on(values.get(ENABLED_KEY) or "1"):
        return None
    return now.replace(hour=_scheduled_hour(values.get(HOUR_KEY) or DEFAULT_HOUR), minute=0, second=0, microsecond=0)


async def _is_due(session: AsyncSession, now: datetime) -> _Due | None:
    """Due from the scheduled hour until a backup succeeds, with an hour between tries.

    A night missed while the server was off is caught up. A new install, with no try on record,
    waits for its first scheduled hour.
    """
    if not on(await get_setting(session, ENABLED_KEY, "1")):
        return None
    hour = _scheduled_hour(await get_setting(session, HOUR_KEY, str(DEFAULT_HOUR)))
    slot = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if slot > now:
        slot -= timedelta(days=1)
    last_ok = await _stored_time(session, LAST_OK_KEY)
    attempt = await _stored_time(session, LAST_ATTEMPT_KEY)
    if last_ok is None and attempt is None:
        return _Due(is_retry=False) if now.hour == hour else None
    if last_ok is not None and last_ok >= slot:
        return None
    if attempt is not None and now - attempt < RETRY_INTERVAL:
        return None
    return _Due(is_retry=attempt is not None and attempt >= slot)


async def _report(session: AsyncSession, due: _Due, text: str) -> None:
    if not due.is_retry:
        await notify_backup_problem(session, text)


async def run_nightly_backup(session: AsyncSession, now: datetime) -> str:
    """One automatic backup per UTC day, tried hourly until it works; returns skipped, ok, unverified or failed."""
    due = await _is_due(session, now)
    if due is None:
        return "skipped"
    # Claim the try before the long work, so the next tick does not start a second run.
    await set_setting(session, LAST_ATTEMPT_KEY, now.isoformat())
    await session.commit()
    include_env = on(await get_setting(session, INCLUDE_ENV_KEY, "0"))
    try:
        meta = await asyncio.to_thread(create_backup, note="scheduled", include_env=include_env, created_by="scheduler")
    except Exception:  # noqa: BLE001 - any build failure is reported; nothing was changed
        logger.exception("scheduled backup failed")
        await _report(session, due, FAILED_MESSAGE)
        return "failed"
    path = Path(str(meta.get("path") or ""))
    verified, error, _manifest = await asyncio.to_thread(validate_backup_archive, path)
    await set_setting(session, VERIFY_KEY, "1" if verified else "0")
    if verified:
        await set_setting(session, LAST_OK_KEY, now.isoformat())
    await session.commit()
    await prune_to_configured_retention(session)
    if not verified:
        logger.warning("scheduled backup verify failed: %s", error)
        await _report(session, due, UNVERIFIED_MESSAGE)
        return "unverified"
    if meta.get("limit_warning"):
        await notify_backup_problem(session, f"⚠️ {meta['limit_warning']}")
    try:
        await send_backup(
            session, path, include_env=bool(meta.get("include_env")),
            caption=f"💾 بکاپ خودکار PGClockBot — {format_date(now, with_time=True)}",
        )
    except Exception:  # noqa: BLE001 - a failed delivery must not undo a good backup
        logger.exception("scheduled backup telegram delivery failed")
    logger.info("scheduled backup ok id=%s", meta.get("id"))
    return "ok"
