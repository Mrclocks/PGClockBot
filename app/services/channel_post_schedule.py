"""Time-driven channel work: sending scheduled posts when due, cancelling them, and dropping channels nobody
approved.

A due post is claimed with one ``UPDATE … WHERE status = 'scheduled'`` before Telegram is called, so two workers
(or a worker and a cancel) never send it twice; once claimed it goes through the same delivery as a post sent now,
including the review state for an unknown outcome. The channel is read again at send time: a channel that lost
the bot's rights or its approval fails the post instead of posting into it. Each post and each channel is handled
on its own; one failure is logged and the batch carries on.

A channel the bot was added to by someone who is not the tenant's staff waits for approval; after
``PENDING_DAYS`` it is removed and the bot leaves it, so strangers cannot fill a tenant's list.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import ChannelPost, ShopChannel
from app.services.channel_posts import (
    ERROR_NO_BOT,
    ERROR_NO_RIGHTS,
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_SCHEDULED,
    STATUS_SENDING,
    deliver_post,
    forget_media_file,
    stored_media,
)
from app.services.message_buttons import shop_key
from app.services.shop_channels import STATUS_ACTIVE, STATUS_PENDING

logger = logging.getLogger(__name__)

BotOpener = Callable[[AsyncSession, int | None], AbstractAsyncContextManager[Bot | None]]
DUE_BATCH = 20
PENDING_DAYS = 7
EXPIRE_BATCH = 50


def _tenant(key: int) -> int | None:
    return int(key) or None


async def due_post_ids(session: AsyncSession, *, now: datetime, limit: int = DUE_BATCH) -> list[int]:
    rows = await session.scalars(
        select(ChannelPost.id)
        .where(ChannelPost.status == STATUS_SCHEDULED, ChannelPost.send_after <= now)
        .order_by(ChannelPost.send_after, ChannelPost.id)
        .limit(limit)
    )
    return [int(post_id) for post_id in rows]


async def claim_due(session: AsyncSession, post_id: int, *, now: datetime) -> ChannelPost | None:
    """Move one due post from «scheduled» to «sending»; ``None`` when it was cancelled or taken meanwhile."""
    claimed = await session.scalar(
        update(ChannelPost)
        .where(ChannelPost.id == int(post_id), ChannelPost.status == STATUS_SCHEDULED, ChannelPost.send_after <= now)
        .values(status=STATUS_SENDING)
        .returning(ChannelPost.id)
    )
    await session.commit()
    return await session.get(ChannelPost, int(claimed), populate_existing=True) if claimed else None


async def _fail(session: AsyncSession, post: ChannelPost, code: str) -> None:
    await session.execute(
        update(ChannelPost).where(ChannelPost.id == post.id).values(status=STATUS_FAILED, error=code)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    await forget_media_file(post)


async def send_one_due(session: AsyncSession, post_id: int, open_bot: BotOpener, *, now: datetime) -> bool:
    """Send one due post; True when it went out."""
    post = await claim_due(session, post_id, now=now)
    if post is None:
        return False
    channel = await session.scalar(
        select(ShopChannel).where(ShopChannel.id == post.channel_id, ShopChannel.shop_key == post.shop_key)
    )
    if channel is None or channel.status != STATUS_ACTIVE or not channel.can_post:
        await _fail(session, post, ERROR_NO_RIGHTS)
        return False
    async with open_bot(session, _tenant(int(post.shop_key))) as bot:
        if bot is None:
            await _fail(session, post, ERROR_NO_BOT)
            return False
        try:
            await deliver_post(session, bot, channel=channel, post=post, media=stored_media(post))
        except ValueError:
            logger.info("scheduled channel post %s not sent", post_id)
            return False
    return True


async def send_due_posts(
    sessions: async_sessionmaker[AsyncSession], open_bot: BotOpener, *, now: datetime | None = None
) -> int:
    """Send the scheduled posts that are due; how many went out."""
    now = now or datetime.now(timezone.utc)
    async with sessions() as session:
        ids = await due_post_ids(session, now=now)
    sent = 0
    for post_id in ids:
        try:
            async with sessions() as session:
                sent += int(await send_one_due(session, post_id, open_bot, now=now))
        except Exception:
            logger.exception("scheduled channel post %s failed", post_id)
    return sent


async def cancel_scheduled(session: AsyncSession, shop_id: int | None, post_id: int) -> bool:
    """Cancel one of the tenant's posts that has not been sent yet; False when it is not (any more) scheduled."""
    post = await session.scalar(
        update(ChannelPost)
        .where(ChannelPost.id == int(post_id), ChannelPost.shop_key == shop_key(shop_id), ChannelPost.status == STATUS_SCHEDULED)
        .values(status=STATUS_CANCELLED)
        .returning(ChannelPost)
    )
    await session.commit()
    if post is None:
        return False
    await forget_media_file(post)
    return True


async def expire_pending_channels(
    sessions: async_sessionmaker[AsyncSession], open_bot: BotOpener, *, now: datetime | None = None
) -> int:
    """Remove channels still waiting for approval after ``PENDING_DAYS`` and leave them; how many were removed."""
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=PENDING_DAYS)
    async with sessions() as session:
        rows = (
            await session.execute(
                delete(ShopChannel)
                .where(ShopChannel.id.in_(
                    select(ShopChannel.id)
                    .where(ShopChannel.status == STATUS_PENDING, ShopChannel.created_at < cutoff)
                    .limit(EXPIRE_BATCH)
                ), ShopChannel.status == STATUS_PENDING)
                .returning(ShopChannel.shop_key, ShopChannel.chat_id)
            )
        ).all()
        await session.commit()
    for key, chat_id in rows:
        try:
            async with sessions() as session, open_bot(session, _tenant(int(key))) as bot:
                if bot is not None:
                    await bot.leave_chat(int(chat_id))
        except (TelegramAPIError, OSError):
            logger.info("bot did not leave unapproved channel %s", chat_id, exc_info=True)
    return len(rows)
