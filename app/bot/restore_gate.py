"""Answer bot updates with a short notice while a backup restore holds customer traffic."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.exceptions import TelegramAPIError
from aiogram.types import TelegramObject, Update

from app.services.restore_gate import GATE_MESSAGE, gate_closed

logger = logging.getLogger(__name__)


class RestoreGateMiddleware(BaseMiddleware):
    """Outermost update middleware: no handler (and no database session) runs while the gate is closed."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not gate_closed() or not isinstance(event, Update):
            return await handler(event, data)
        try:
            if event.callback_query is not None:
                await event.callback_query.answer(GATE_MESSAGE, show_alert=True)
            elif event.message is not None:
                await event.message.answer(GATE_MESSAGE)
        except TelegramAPIError:
            logger.debug("could not send the restore notice", exc_info=True)
        return None
