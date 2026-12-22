"""Long polling of one bot: take updates from Telegram and hand them to the shared update scheduler."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import Bot

logger = logging.getLogger(__name__)

POLL_TIMEOUT_SEC = 25
RETRY_FIRST_SEC = 3.0
RETRY_MAX_SEC = 60.0

Submit = Callable[[Any], Awaitable[Any]]


async def _remove_webhook(bot: Bot, label: str) -> bool:
    """Telegram refuses getUpdates while a webhook is set. Waiting updates are kept."""
    try:
        await bot.delete_webhook(drop_pending_updates=False)
    except Exception:  # noqa: BLE001 - tried again after the next failed getUpdates
        logger.warning("%s: webhook not removed yet", label, exc_info=True)
        return False
    return True


async def poll_updates(bot: Bot, submit: Submit, *, label: str, allowed_updates: list[str] | None = None) -> None:
    """Poll until cancelled; a failure pauses for a growing time and never ends the loop."""
    offset: int | None = None
    ready = await _remove_webhook(bot, label)
    delay = RETRY_FIRST_SEC
    while True:
        try:
            if not ready:
                ready = await _remove_webhook(bot, label)
            updates = await bot.get_updates(offset=offset, timeout=POLL_TIMEOUT_SEC, allowed_updates=allowed_updates)
            delay = RETRY_FIRST_SEC
            for update in updates:
                offset = update.update_id + 1
                await submit(update)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - network, Telegram or a refused token: keep trying
            logger.warning("%s get_updates error: %s", label, exc)
            await asyncio.sleep(delay)
            delay = min(delay * 2, RETRY_MAX_SEC)
