"""Ready texts for messages to customers: one shop's own (or the platform's), with tags and variables kept.

A text is checked like a message when it is saved, and again when it is sent: a saved text may outlive the
shop's permission to send links.
"""

from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import MessageTextPreset
from app.services.group_message_text import checked_message_html
from app.services.message_buttons import shop_key, shop_may_link
from app.services.message_html import html_visible_text
from app.services.numbers import to_fa_digits

PRESETS_PER_SHOP = 30
NAME_MAX = 40
TEXT_MAX = 4000


async def list_text_presets(session: AsyncSession, shop_id: int | None) -> list[MessageTextPreset]:
    rows = await session.scalars(
        select(MessageTextPreset)
        .where(MessageTextPreset.shop_key == shop_key(shop_id))
        .order_by(MessageTextPreset.name)
        .limit(PRESETS_PER_SHOP)
    )
    return list(rows)


def _checked_name(raw: str) -> str:
    name = " ".join("".join(char if char.isprintable() else " " for char in raw).split())
    if not 1 <= len(name) <= NAME_MAX:
        raise ValueError(f"نام متن ۱ تا {to_fa_digits(NAME_MAX)} حرف است")
    return name


async def _checked_text(session: AsyncSession, shop_id: int | None, raw: str) -> str:
    text = checked_message_html(raw.strip(), allow_links=await shop_may_link(session, shop_id))
    if not html_visible_text(text).strip():
        raise ValueError("متن پیام خالی است")
    if len(text) > TEXT_MAX:
        raise ValueError(f"متن حداکثر {to_fa_digits(TEXT_MAX)} حرف است")
    return text


async def save_text_preset(session: AsyncSession, shop_id: int | None, *, name: str, text: str) -> MessageTextPreset:
    """Create a ready text, or replace the one this shop already has under the name."""
    clean_name, clean_text, key = _checked_name(name), await _checked_text(session, shop_id, text), shop_key(shop_id)
    row = await session.scalar(
        select(MessageTextPreset).where(MessageTextPreset.shop_key == key, MessageTextPreset.name == clean_name)
    )
    if row is None:
        saved = await session.scalar(
            select(func.count()).select_from(MessageTextPreset).where(MessageTextPreset.shop_key == key)
        )
        if int(saved or 0) >= PRESETS_PER_SHOP:
            raise ValueError(f"حداکثر {to_fa_digits(PRESETS_PER_SHOP)} متن آماده ذخیره می‌شود")
        row = MessageTextPreset(shop_key=key, name=clean_name, text=clean_text)
        session.add(row)
    row.text = clean_text
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise ValueError("متنی با همین نام هم‌زمان ذخیره شد؛ دوباره ذخیره کنید") from None
    return row


async def delete_text_preset(session: AsyncSession, shop_id: int | None, preset_id: int) -> bool:
    """Delete a ready text of this shop only; False when it is not this shop's."""
    result = await session.execute(
        delete(MessageTextPreset).where(
            MessageTextPreset.id == int(preset_id), MessageTextPreset.shop_key == shop_key(shop_id)
        )
    )
    await session.commit()
    return bool(result.rowcount)
