"""The bot settings of the update being handled, for buttons built without them.

Many screens build their «بازگشت» button without passing the settings. The label, color and
icon of that button are the admin's (or the shop's) own choice, so a screen that forgets them
would show a different back button than the rest of the bot. ``ScreenSettingsMiddleware`` loads
the settings of this bot once per update; ``keyboards._ikb`` uses them for a back button whose
caller passed none.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject
from sqlalchemy.exc import SQLAlchemyError

from app.services.db_safe import rollback_quiet
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)

_settings: ContextVar[dict[str, str] | None] = ContextVar("screen_settings", default=None)


def screen_settings() -> dict[str, str] | None:
    """Settings of the bot handling this update, or None outside an update."""
    return _settings.get()


@contextmanager
def using_screen_settings(ui: dict[str, str] | None) -> Iterator[None]:
    token = _settings.set(ui)
    try:
        yield
    finally:
        _settings.reset(token)


class ScreenSettingsMiddleware(BaseMiddleware):
    """Loads this bot's settings (shop settings on a shop bot) before the handler runs."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        session = data.get("session")
        ui: dict[str, str] | None = None
        if session is not None:
            try:
                ui = await get_all_settings(session)
            except SQLAlchemyError:
                # The handler still runs; back buttons fall back to the default look.
                logger.warning("screen settings could not be loaded", exc_info=True)
                await rollback_quiet(session)
        with using_screen_settings(ui):
            return await handler(event, data)
