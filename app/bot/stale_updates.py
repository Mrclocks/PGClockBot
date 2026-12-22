"""Leave out messages that waited in Telegram too long, but never a payment or a receipt.

Updates sent while the service was down are delivered when it is back. Answering a day-old question is
noise; a receipt or a payment is money and is handled however late it arrives. A button tap carries no
time of its own (only the time of the message it is under), so it is always handled.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject, Update

logger = logging.getLogger(__name__)

UPDATE_MAX_AGE = timedelta(hours=24)


def _may_be_payment(message: Message) -> bool:
    return bool(message.photo or message.document or message.successful_payment)


def is_stale(update: Update, *, now: datetime | None = None) -> bool:
    message = update.message
    if message is None or _may_be_payment(message):
        return False
    sent = message.date if message.date.tzinfo else message.date.replace(tzinfo=timezone.utc)
    return (now or datetime.now(timezone.utc)) - sent > UPDATE_MAX_AGE


class StaleUpdateMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, Update) and is_stale(event):
            logger.info("update %s is older than %s and was not handled", event.update_id, UPDATE_MAX_AGE)
            return None
        return await handler(event, data)
