"""Answer bot updates with a short notice while a restore, or the review after it, holds customer traffic."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.exceptions import TelegramAPIError
from aiogram.types import TelegramObject, Update

from app.config import get_settings
from app.services.restore_gate import GATE_MESSAGE, gate_closed
from app.services.restore_review import OWNER_REVIEW_MESSAGE, REVIEW_MESSAGE, review_waiting

logger = logging.getLogger(__name__)


def _notice(update: Update) -> str | None:
    """What to answer now; None when the bot is open."""
    if gate_closed():
        return GATE_MESSAGE
    if not review_waiting():
        return None
    event = update.callback_query or update.message
    sender = event.from_user if event is not None else None
    return OWNER_REVIEW_MESSAGE if sender is not None and sender.id in get_settings().admin_ids else REVIEW_MESSAGE


class RestoreGateMiddleware(BaseMiddleware):
    """Outermost update middleware: no handler (and no database session) runs while the gate is closed."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        notice = _notice(event) if isinstance(event, Update) else None
        if notice is None:
            return await handler(event, data)
        try:
            if event.callback_query is not None:
                await event.callback_query.answer(notice, show_alert=True)
            elif event.message is not None:
                await event.message.answer(notice)
        except TelegramAPIError:
            logger.debug("could not send the restore notice", exc_info=True)
        return None
