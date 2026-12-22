"""The copy of a backup that leaves the server: always encrypted with the owner's passphrase."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.backup import BUILD_DIR_PREFIX, ensure_backup_dir
from app.services.backup_crypto import SUFFIX, encrypt_file
from app.services.backup_settings import PASSPHRASE_KEY
from app.services.secret_box import decrypt_secret
from app.services.users import get_setting

PASSPHRASE_MISSING_MESSAGE = (
    "بکاپ فقط رمزدار از سرور بیرون می‌رود. اول «رمز بکاپ» را در وب‌پنل ← تنظیمات ← بکاپ بگذارید."
)


class PassphraseMissing(ValueError):
    """No passphrase is saved; the message is safe to show to the owner."""

    def __init__(self) -> None:
        super().__init__(PASSPHRASE_MISSING_MESSAGE)


async def saved_passphrase(session: AsyncSession) -> str:
    return decrypt_secret(await get_setting(session, PASSPHRASE_KEY, "")) or ""


async def build_export(session: AsyncSession, path: Path) -> Path:
    """An encrypted copy of ``path`` in a folder of its own; the caller drops it with ``drop_export``."""
    passphrase = await saved_passphrase(session)
    if not passphrase:
        raise PassphraseMissing
    # The build prefix lets the next backup clear a copy that a crash left behind.
    folder = ensure_backup_dir() / f"{BUILD_DIR_PREFIX}export-{uuid4().hex}"
    sealed = folder / (path.name + SUFFIX)
    await asyncio.to_thread(folder.mkdir, mode=0o700)
    try:
        await asyncio.to_thread(encrypt_file, path, sealed, passphrase)
    except BaseException:
        await asyncio.to_thread(drop_export, sealed)
        raise
    return sealed


def drop_export(sealed: Path) -> None:
    sealed.unlink(missing_ok=True)
    if sealed.parent.is_dir() and sealed.parent.name.startswith(BUILD_DIR_PREFIX):
        sealed.parent.rmdir()


@asynccontextmanager
async def exported(session: AsyncSession, path: Path) -> AsyncIterator[Path]:
    sealed = await build_export(session, path)
    try:
        yield sealed
    finally:
        await asyncio.to_thread(drop_export, sealed)
