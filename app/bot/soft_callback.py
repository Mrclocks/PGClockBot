"""A menu tap dressed as an inline tap, so one handler serves the reply keyboard and inline buttons."""

from __future__ import annotations

import logging
from typing import Any

from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from app.bot import keyboards as kb

logger = logging.getLogger(__name__)

DENIAL_TEXT_LIMIT = 500


class SoftCallback:
    """Duck-typed CallbackQuery so inline handlers can edit a bot-owned message."""

    def __init__(self, message: Message, data: str, *, back_callback: str | None = None) -> None:
        self.id = "reply"
        self.from_user = message.from_user
        self.message = message
        self.data = data
        self.bot = message.bot
        # A denial replaces the «⏳» bubble, so it always keeps a way out.
        self._denial_markup = InlineKeyboardMarkup(
            inline_keyboard=[[kb.back_button(None, back_callback)] if back_callback else [kb.home_button(None)]]
        )

    async def answer(self, *args: Any, **kwargs: Any) -> bool:
        # Show denial / alert text on the ⏳ bubble (no-op answer would leave it stuck)
        text = args[0] if args else kwargs.get("text")
        if text:
            try:
                await self.message.edit_text(str(text)[:DENIAL_TEXT_LIMIT], reply_markup=self._denial_markup)
            except TelegramAPIError:
                logger.debug("soft callback denial edit failed", exc_info=True)
        return True


def is_tap(target: object) -> bool:
    """True for a button tap, inline or a menu tap dressed as one; its panel is ``target.message``."""
    return isinstance(target, (CallbackQuery, SoftCallback))
