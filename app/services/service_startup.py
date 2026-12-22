"""Connect the platform bot and the shop bots to Telegram after the web panel is open.

Telegram may be unreachable when the service starts. The connection runs in the background and is tried
until it works, so the panel opens at once and the bots, their jobs and the shops start by themselves
when Telegram is back; nobody has to restart the service.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urlparse

from aiogram import Bot, Dispatcher
from aiogram.types import User

from app.config import get_settings
from app.services.bot_polling import poll_updates
from app.services.bot_updates import get_update_scheduler
from app.services.pasarguard import get_pg
from app.services.reseller_bots import ResellerBotManager
from app.services.setup_wizard import normalize_webhook_base_url, telegram_webhook_endpoint
from app.services.webhook_secret import ensure_webhook_secret
from app.services.webhook_watch import mark_served_polling, mark_served_webhook

logger = logging.getLogger(__name__)

RETRY_FIRST_SEC = 5.0
RETRY_MAX_SEC = 300.0


@dataclass(slots=True)
class BotRuntime:
    """The running Telegram side of the service; ``start`` returns at once, ``stop`` waits for the end."""

    bot: Bot
    dispatcher: Dispatcher
    shops: ResellerBotManager
    # Runs once, after the first successful getMe: menu button, notification jobs.
    on_connected: Callable[[Bot], Awaitable[None]]
    _tasks: tuple[asyncio.Task[None], ...] = ()

    def start(self) -> None:
        self._tasks = tuple(
            asyncio.create_task(_logged(work, name), name=name)
            for name, work in (
                ("main-bot", self._run_main_bot()),
                ("shop-bots", self.shops.keep_starting()),
                ("pasarguard-login", _pasarguard_login()),
            )
        )

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.shops.stop_all()

    async def _run_main_bot(self) -> None:
        me = await _connect(self.bot)
        logger.info("Bot online as @%s (id=%s) · admins=%s", me.username, me.id, get_settings().admin_ids)
        await self.on_connected(self.bot)
        if await _use_webhook(self.bot):
            return
        mark_served_polling()
        logger.info("Starting long-polling…")
        updates = get_update_scheduler()
        await poll_updates(
            self.bot,
            lambda update: updates.submit(self.dispatcher, self.bot, update),
            label="main bot",
            allowed_updates=self.dispatcher.resolve_used_update_types(),
        )


async def _logged(work: Awaitable[None], name: str) -> None:
    try:
        await work
    except Exception:  # noqa: BLE001 - last resort of a background task; the web panel stays up
        logger.exception("%s stopped with an error", name)


async def _connect(bot: Bot) -> User:
    """Ask Telegram who the bot is until it answers."""
    delay = RETRY_FIRST_SEC
    while True:
        try:
            return await asyncio.wait_for(bot.get_me(request_timeout=12), timeout=15)
        except Exception as exc:  # noqa: BLE001 - network, proxy or a refused token: the panel shows it, we retry
            logger.warning("Cannot connect to Telegram (%s: %s); trying again in %ss", type(exc).__name__, exc, int(delay))
        await asyncio.sleep(delay)
        delay = min(delay * 2, RETRY_MAX_SEC)


async def _use_webhook(bot: Bot) -> bool:
    """Register the configured webhook; False when there is none or Telegram refused it (then poll)."""
    settings = get_settings()
    base, path, full = telegram_webhook_endpoint(settings.webhook_url, settings.webhook_path)
    if not base:
        return False
    configured_path = urlparse(normalize_webhook_base_url(settings.webhook_url)).path
    if configured_path not in {"", "/"}:
        logger.warning("WEBHOOK_URL had a path component %r; using origin %s with path %s", configured_path, base, path)
    secret = (settings.webhook_secret_token or "").strip() or ensure_webhook_secret()
    try:
        await asyncio.wait_for(
            bot.set_webhook(full, drop_pending_updates=False, secret_token=secret, request_timeout=20), timeout=25
        )
    except Exception:  # noqa: BLE001 - polling always works, a refused address must not stop the bot
        logger.exception(
            "set_webhook failed for %s — falling back to long-polling "
            "(check WEBHOOK_URL is https origin-only and reachable)",
            full,
        )
        return False
    mark_served_webhook(path)
    logger.info("Webhook set: %s (secret token enabled)", full)
    return True


async def _pasarguard_login() -> None:
    try:
        await get_pg().ensure_token()
        logger.info("PasarGuard panel login OK · %s", get_settings().pg_base_url)
    except Exception:  # noqa: BLE001 - every panel call logs in again; this is only an early hint
        logger.exception(
            "PasarGuard login FAILED — fix PG_BASE_URL / PG_USERNAME / PG_PASSWORD (use https://host only, no path)"
        )
