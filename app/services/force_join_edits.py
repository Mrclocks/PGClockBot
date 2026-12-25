"""Add, edit, reorder and remove force-join channels from the bots.

The list is the same ``force_join_channel`` setting the web edits: JSON entries
``{id, required, link?, title?}`` read with ``parse_force_join_entries`` and saved with
``serialize_force_join_entries``, so a channel's title and invite link survive a bot edit.
Each change re-reads the list under a per-shop lock. An entry is addressed by a short key
derived from its channel id, so callback data stays small and a stale button finds nothing.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.numbers import to_fa_digits
from app.services.users import (
    get_setting,
    normalize_force_join_channel_id,
    normalize_force_join_invite_link,
    parse_force_join_entries,
    serialize_force_join_entries,
    set_setting,
)

Channel = dict[str, Any]

SETTING_KEY = "force_join_channel"
MAX_CHANNELS = 10
TITLE_MAX = 64
CLEAR_VALUE = "-"

FULL_LIST = f"حداکثر {to_fa_digits(MAX_CHANNELS)} کانال در این فهرست جا می‌شود."
NOT_FOUND = "این کانال دیگر در فهرست نیست."
DUPLICATE = "این کانال قبلاً در فهرست هست."
BAD_CHANNEL = "شناسه را به شکل @username، -100… یا لینک t.me بفرستید."
BAD_LINK = "لینک را به شکل https://t.me/… یا @username بفرستید، یا «🗑 پاک کردن» را بزنید."
INVITE_ONLY = "این کانال فقط با لینک دعوتش ثبت شده؛ برای لینک تازه آن را حذف و دوباره اضافه کنید."

_locks: dict[int | None, asyncio.Lock] = {}


def _lock(shop_id: int | None) -> asyncio.Lock:
    return _locks.setdefault(shop_id, asyncio.Lock())


def channel_key(channel: Channel) -> str:
    """Short stable key of one entry, derived from its channel id."""
    return hashlib.sha256(str(channel.get("id") or "").lower().encode()).hexdigest()[:10]


def find_channel(channels: list[Channel], key: str) -> Channel | None:
    return next((channel for channel in channels if channel_key(channel) == key), None)


def channel_label(channel: Channel) -> str:
    return str(channel.get("title") or channel.get("id") or "")[:TITLE_MAX]


def clean_channel(raw: str | None) -> Channel:
    """A new entry from a typed id, @username or t.me link; ``ValueError`` carries the message."""
    text = str(raw or "").strip()
    if not text or any(ch.isspace() for ch in text):
        raise ValueError(BAD_CHANNEL)
    entries = parse_force_join_entries(serialize_force_join_entries([{"id": text}]))
    if not entries:
        raise ValueError(BAD_CHANNEL)
    entry = entries[0]
    channel_id = str(entry["id"])
    if not (channel_id.startswith(("@", "https://", "tg://")) or channel_id.lstrip("-").isdigit()):
        raise ValueError(BAD_CHANNEL)
    return {key: entry[key] for key in ("id", "link") if entry.get(key)} | {"required": True}


def clean_title(raw: str | None) -> str:
    text = " ".join(str(raw or "").split())
    return "" if text == CLEAR_VALUE else text[:TITLE_MAX]


def clean_link(raw: str | None) -> str:
    text = str(raw or "").strip()
    if text == CLEAR_VALUE:
        return ""
    link = normalize_force_join_invite_link(text)
    if not link:
        raise ValueError(BAD_LINK)
    return link


async def list_channels(session: AsyncSession, shop_id: int | None) -> list[Channel]:
    return parse_force_join_entries(await get_setting(session, SETTING_KEY, reseller_id=shop_id))


async def _save(session: AsyncSession, shop_id: int | None, channels: list[Channel]) -> list[Channel]:
    value = serialize_force_join_entries(channels)
    await set_setting(session, SETTING_KEY, value, reseller_id=shop_id)
    return parse_force_join_entries(value)


async def add_channel(session: AsyncSession, shop_id: int | None, raw: str | None) -> tuple[list[Channel], str]:
    """Append a required channel; returns the saved list and the new entry's key."""
    new = clean_channel(raw)
    async with _lock(shop_id):
        channels = await list_channels(session, shop_id)
        if len(channels) >= MAX_CHANNELS:
            raise ValueError(FULL_LIST)
        key = channel_key(new)
        if find_channel(channels, key) is not None:
            raise ValueError(DUPLICATE)
        return await _save(session, shop_id, [*channels, new]), key


async def _change(
    session: AsyncSession, shop_id: int | None, key: str, change: Callable[[list[Channel], int], list[Channel]]
) -> list[Channel]:
    async with _lock(shop_id):
        channels = await list_channels(session, shop_id)
        index = next((i for i, channel in enumerate(channels) if channel_key(channel) == key), None)
        if index is None:
            raise ValueError(NOT_FOUND)
        return await _save(session, shop_id, change([dict(channel) for channel in channels], index))


async def set_required(session: AsyncSession, shop_id: int | None, key: str, *, on: bool) -> list[Channel]:
    """Set an explicit state, so a repeated tap changes nothing."""

    def change(channels: list[Channel], index: int) -> list[Channel]:
        channels[index]["required"] = on
        return channels

    return await _change(session, shop_id, key, change)


async def set_title(session: AsyncSession, shop_id: int | None, key: str, raw: str | None) -> list[Channel]:
    title = clean_title(raw)

    def change(channels: list[Channel], index: int) -> list[Channel]:
        channels[index].pop("title", None)
        if title:
            channels[index]["title"] = title
        return channels

    return await _change(session, shop_id, key, change)


async def set_link(session: AsyncSession, shop_id: int | None, key: str, raw: str | None) -> list[Channel]:
    """Replace the join link of the button; an invite-only entry keeps its link as its id."""
    link = clean_link(raw)

    def change(channels: list[Channel], index: int) -> list[Channel]:
        channel = channels[index]
        if not normalize_force_join_channel_id(str(channel.get("id") or "")):
            raise ValueError(INVITE_ONLY)
        channel.pop("link", None)
        if link:
            channel["link"] = link
        return channels

    return await _change(session, shop_id, key, change)


async def move_channel(session: AsyncSession, shop_id: int | None, key: str, *, up: bool) -> list[Channel]:
    def change(channels: list[Channel], index: int) -> list[Channel]:
        target = index - 1 if up else index + 1
        if 0 <= target < len(channels):
            channels[index], channels[target] = channels[target], channels[index]
        return channels

    return await _change(session, shop_id, key, change)


async def delete_channel(session: AsyncSession, shop_id: int | None, key: str) -> list[Channel]:
    return await _change(session, shop_id, key, lambda channels, index: channels[:index] + channels[index + 1 :])
