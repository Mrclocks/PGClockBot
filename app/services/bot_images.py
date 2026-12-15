"""Images staff send from the bots: the QR background and the bot's Telegram profile photo.

An image is checked with Pillow before it is kept (a real JPEG, PNG or WebP, at most
``MAX_IMAGE_BYTES`` and ``MAX_PIXELS``), written under the uploads folder with a random name,
and saved in the shop's own settings (``shop_id`` None = the platform). The profile photo goes
to Telegram first, through the same call as the web «هویت ربات» tab, and is stored only once
Telegram took it. The image work runs in a thread, never on the event loop.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from io import BytesIO

from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import DATA_DIR
from app.services.bot_appearance import (
    PANEL_PHOTO_SOURCE,
    PHOTO_SOURCE_SETTING,
    PROFILE_APPLY_FAILED,
    PROFILE_NO_TOKEN,
    PROFILE_READ_FAILED,
    apply_appearance,
    fetch_appearance,
)
from app.services.qrcode_gen import QR_BACKGROUND_KEY
from app.services.users import set_setting, set_settings_bulk

logger = logging.getLogger(__name__)

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 25_000_000
IMAGE_EXTENSIONS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
PROFILE_PHOTO_SETTING = "bot_tg_photo"
NOT_AN_IMAGE = "فایل یک تصویر JPG، PNG یا WebP سالم نیست."
TOO_LARGE = "حجم تصویر بیش از ۵ مگابایت است."
PROFILE_NEEDS_JPEG = "عکس پروفایل ربات باید JPG باشد؛ آن را به‌صورت عکس (نه فایل) بفرستید."


def _image_extension(data: bytes) -> str:
    try:
        with Image.open(BytesIO(data)) as image:
            image_format = image.format or ""
            width, height = image.size
            image.verify()
    except (OSError, ValueError, Image.DecompressionBombError, SyntaxError):
        raise ValueError(NOT_AN_IMAGE) from None
    if image_format not in IMAGE_EXTENSIONS or width * height > MAX_PIXELS:
        raise ValueError(NOT_AN_IMAGE)
    return IMAGE_EXTENSIONS[image_format]


async def checked_image(data: bytes) -> str:
    """The file extension of a usable image; ``ValueError`` with a message to show otherwise."""
    if not data:
        raise ValueError(NOT_AN_IMAGE)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(TOO_LARGE)
    return await asyncio.to_thread(_image_extension, data)


def _write(name: str, data: bytes) -> str:
    folder = DATA_DIR / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(data)
    return f"uploads/{name}"


def _file_name(kind: str, shop_id: int | None, extension: str) -> str:
    if extension not in IMAGE_EXTENSIONS.values():
        raise ValueError(NOT_AN_IMAGE)
    owner = f"r{int(shop_id)}" if shop_id else "main"
    return f"{owner}_{kind}_{secrets.token_hex(6)}{extension}"


async def save_qr_background(session: AsyncSession, *, shop_id: int | None, data: bytes) -> None:
    extension = await checked_image(data)
    stored = await asyncio.to_thread(_write, _file_name(QR_BACKGROUND_KEY, shop_id, extension), data)
    await set_setting(session, QR_BACKGROUND_KEY, stored, reseller_id=shop_id)


async def clear_qr_background(session: AsyncSession, *, shop_id: int | None) -> None:
    await set_setting(session, QR_BACKGROUND_KEY, "", reseller_id=shop_id)


async def update_bot_profile_photo(
    session: AsyncSession, *, token: str | None, shop_id: int | None, data: bytes | None
) -> None:
    """Set (``data``) or remove (None) the bot's profile photo in Telegram, then keep the panel's copy.

    The profile texts are read from Telegram first and pushed back unchanged.
    """
    if data is not None and await checked_image(data) != ".jpg":
        raise ValueError(PROFILE_NEEDS_JPEG)
    if not (token or "").strip():
        raise ValueError(PROFILE_NO_TOKEN)
    current = await fetch_appearance(token or "")
    if not current.ok:
        raise ValueError(PROFILE_READ_FAILED)
    result = await apply_appearance(
        token or "", name=current.name, description=current.description,
        short_description=current.short_description, photo_bytes=data, remove_photo=data is None,
        is_platform_bot=shop_id is None,
    )
    if not result.ok:
        logger.warning("bot profile photo refused shop=%s", shop_id)
        raise ValueError(PROFILE_APPLY_FAILED)
    stored = ""
    if data is not None:
        stored = await asyncio.to_thread(_write, _file_name(PROFILE_PHOTO_SETTING, shop_id, ".jpg"), data)
    await set_settings_bulk(
        session,
        {PROFILE_PHOTO_SETTING: stored, PHOTO_SOURCE_SETTING: PANEL_PHOTO_SOURCE if stored else ""},
        reseller_id=shop_id,
    )
