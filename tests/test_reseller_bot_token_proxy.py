"""A shop bot token sent in the bot is checked through the Telegram proxy, like every other Telegram call."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app.bot.handlers import reseller_settings


class TokenCheckTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_check_uses_the_configured_telegram_session(self) -> None:
        proxied = object()
        probe = SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="ShopBot", id=9)),
            session=SimpleNamespace(close=AsyncMock()),
        )
        make_bot = MagicMock(return_value=probe)
        with (
            patch("aiogram.Bot", make_bot),
            patch.object(reseller_settings, "telegram_session", return_value=proxied),
            patch.object(reseller_settings, "_gate", AsyncMock(return_value=(SimpleNamespace(id=1), None))),
            patch.object(reseller_settings, "_close_input", AsyncMock()),
            patch("app.services.resellers.complete_reseller_setup", AsyncMock()) as saved,
            patch("app.services.reseller_bots.start_reseller_bot_for_profile", AsyncMock()),
        ):
            await reseller_settings.bot_token_save(
                SimpleNamespace(text="1:token", answer=AsyncMock()), AsyncMock(), AsyncMock(), SimpleNamespace(id=2)
            )
        make_bot.assert_called_once_with(token="1:token", session=proxied)
        saved.assert_awaited_once()
        probe.session.close.assert_awaited_once()
