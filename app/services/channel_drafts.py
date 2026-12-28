"""Saved channel posts (drafts): staff keep a post's text, media and buttons and publish it later, in any of the
tenant's channels, through the same preview and confirmation as a new post.

Drafts belong to one tenant (``shop_key``); every read, list and delete is scoped by it, so an id from another
tenant reads as missing. A tenant keeps at most ``DRAFTS_PER_SHOP``. Buttons are stored as given and checked
again for the tenant when the draft is published, so a link permission or a plan withdrawn since is dropped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChannelPostDraft
from app.services.broadcast_media import KIND_PHOTO, KIND_VIDEO
from app.services.message_buttons import shop_key
from app.services.numbers import to_fa_digits

DRAFTS_PER_SHOP = 20
TITLE_MAX = 40
FILE_ID_MAX = 256
TOO_MANY = f"حداکثر {to_fa_digits(DRAFTS_PER_SHOP)} پیش‌نویس نگه داشته می‌شود؛ یکی را حذف کنید"
EMPTY = "پیش‌نویس خالی است"
NOT_FOUND = "پیش‌نویس پیدا نشد"
_TAG_RE = re.compile(r"<[^>]*>")
_SPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class DraftContent:
    """What a draft keeps: Telegram HTML text, optional bot media file id and kind, and stored buttons."""

    text: str
    media_kind: str | None = None
    media_file_id: str | None = None
    buttons: str | None = None


def draft_title(text: str, *, media_kind: str | None) -> str:
    """A short plain-text name for the list: the start of the text, or the kind of media."""
    plain = _SPACE_RE.sub(" ", _TAG_RE.sub("", text or "")).strip()
    if plain:
        return plain[:TITLE_MAX]
    return {KIND_PHOTO: "🖼 عکس", KIND_VIDEO: "🎬 ویدیو"}.get(media_kind or "", "بی‌متن")


def _checked(content: DraftContent) -> DraftContent:
    has_media = bool(content.media_kind and content.media_file_id)
    if content.media_kind and content.media_kind not in (KIND_PHOTO, KIND_VIDEO):
        raise ValueError("نوع رسانه نامعتبر است")
    if content.media_file_id and len(content.media_file_id) > FILE_ID_MAX:
        raise ValueError("رسانهٔ پیش‌نویس نامعتبر است")
    if not (content.text or "").strip() and not has_media:
        raise ValueError(EMPTY)
    return content


async def save_draft(
    session: AsyncSession, shop_id: int | None, content: DraftContent, *, created_by: str | None = None
) -> ChannelPostDraft:
    """Keep a post as one of the tenant's drafts; ``ValueError`` when it is empty or the tenant has too many."""
    content = _checked(content)
    key = shop_key(shop_id)
    count = await session.scalar(select(func.count()).select_from(ChannelPostDraft).where(ChannelPostDraft.shop_key == key))
    if int(count or 0) >= DRAFTS_PER_SHOP:
        raise ValueError(TOO_MANY)
    has_media = bool(content.media_kind and content.media_file_id)
    draft = ChannelPostDraft(
        shop_key=key, title=draft_title(content.text, media_kind=content.media_kind if has_media else None),
        text=content.text or "", media_kind=content.media_kind if has_media else None,
        media_file_id=content.media_file_id if has_media else None, buttons=content.buttons or None,
        created_by=(created_by or "")[:128] or None,
    )
    session.add(draft)
    await session.commit()
    await session.refresh(draft)
    return draft


async def list_drafts(session: AsyncSession, shop_id: int | None) -> list[ChannelPostDraft]:
    """The tenant's drafts, newest first (bounded by ``DRAFTS_PER_SHOP``)."""
    return list(
        await session.scalars(
            select(ChannelPostDraft)
            .where(ChannelPostDraft.shop_key == shop_key(shop_id))
            .order_by(ChannelPostDraft.id.desc())
            .limit(DRAFTS_PER_SHOP)
        )
    )


async def get_draft(session: AsyncSession, shop_id: int | None, draft_id: int) -> ChannelPostDraft | None:
    """One of the tenant's drafts; another tenant's reads as missing."""
    return await session.scalar(
        select(ChannelPostDraft).where(ChannelPostDraft.id == int(draft_id), ChannelPostDraft.shop_key == shop_key(shop_id))
    )


async def delete_draft(session: AsyncSession, shop_id: int | None, draft_id: int) -> bool:
    """Delete one of the tenant's drafts; False when it is not (any more) there."""
    result = await session.execute(
        delete(ChannelPostDraft).where(ChannelPostDraft.id == int(draft_id), ChannelPostDraft.shop_key == shop_key(shop_id))
    )
    await session.commit()
    return bool(result.rowcount)
