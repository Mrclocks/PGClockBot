"""Scheduler job: send scheduled channel posts when due, remove posts whose removal time has come, and drop
channels nobody approved in time."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from aiogram import Bot
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import SessionLocal
from app.services.channel_post_actions import remove_due_posts
from app.services.channel_post_schedule import BotOpener, expire_pending_channels, send_due_posts
from app.services.reseller_bots import open_notify_bot_for_reseller

CHANNEL_POSTS_CHECK_MINUTES = 1


def job_bot_opener(platform_bot: Bot) -> BotOpener:
    """The tenant's bot: the running platform bot, or the shop's own bot (closed after use when opened here)."""

    @asynccontextmanager
    async def opener(session: AsyncSession, shop_id: int | None) -> AsyncIterator[Bot | None]:
        if shop_id is None:
            yield platform_bot
            return
        bot, should_close = await open_notify_bot_for_reseller(session, int(shop_id))
        try:
            yield bot
        finally:
            if should_close and bot is not None:
                await bot.session.close()

    return opener


async def run_channel_posts_tick(bot: Bot) -> None:
    opener = job_bot_opener(bot)
    await send_due_posts(SessionLocal, opener)
    await remove_due_posts(SessionLocal, opener)
    await expire_pending_channels(SessionLocal, opener)
