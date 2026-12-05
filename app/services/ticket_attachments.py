"""Fetch a customer's ticket attachment from Telegram for staff on the web panel.

The file id belongs to the bot that received it, so it is read through that desk's bot (the main bot for
the platform, the shop's bot for a shop). Nothing is written to disk; the size is checked before download.
"""

from __future__ import annotations

import logging

from aiogram.exceptions import TelegramAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.reseller_bots import open_notify_bot_for_reseller

logger = logging.getLogger(__name__)

# Telegram lets a bot download files up to 20 MB.
DOWNLOAD_MAX_BYTES = 20 * 1024 * 1024
# Served as a download only; the extension comes from this list, never from the customer's file name.
EXTENSIONS = {".pdf": ("application/pdf", "pdf"), ".txt": ("text/plain", "txt"), ".png": ("image/png", "png"),
              ".webp": ("image/webp", "webp"), ".jpg": ("image/jpeg", "jpg"), ".jpeg": ("image/jpeg", "jpg")}


class AttachmentUnavailable(Exception):
    """The file cannot be fetched now (bot missing, file too large or gone)."""


def attachment_media(kind: str | None, name: str | None) -> tuple[str, str]:
    """The download's media type and extension: a photo is a JPEG; a file keeps only a known extension."""
    if kind == "photo":
        return "image/jpeg", "jpg"
    suffix = "." + (name or "").rsplit(".", 1)[-1].lower() if "." in (name or "") else ""
    return EXTENSIONS.get(suffix, ("application/octet-stream", "bin"))


async def _desk_bot(session: AsyncSession, shop_id: int | None):
    if shop_id:
        bot, should_close = await open_notify_bot_for_reseller(session, int(shop_id))
        if bot is None:
            raise AttachmentUnavailable("shop bot unavailable")
        return bot, should_close
    # Deferred: the bot package imports the API layer's services at import time.
    from app.bot import create_bot

    return create_bot(), True


async def download_ticket_attachment(session: AsyncSession, shop_id: int | None, file_id: str) -> bytes:
    bot, should_close = await _desk_bot(session, shop_id)
    try:
        file = await bot.get_file(file_id)
        if not file.file_path or int(file.file_size or 0) > DOWNLOAD_MAX_BYTES:
            raise AttachmentUnavailable("file too large or missing")
        data = await bot.download_file(file.file_path)
        return data.read() if data is not None else b""
    except TelegramAPIError as exc:
        logger.warning("ticket attachment download failed", exc_info=True)
        raise AttachmentUnavailable("telegram refused") from exc
    finally:
        if should_close:
            await bot.session.close()
