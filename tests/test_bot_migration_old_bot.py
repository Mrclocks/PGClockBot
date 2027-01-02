"""Whether the old bot still receives updates, as Telegram tells it."""

from __future__ import annotations

import unittest
from contextlib import asynccontextmanager
from unittest.mock import MagicMock, patch

import httpx

from app.services.bot_migration import old_bot
from tests.bot_migration_support import MAIN_TOKEN


class OldBotTests(unittest.IsolatedAsyncioTestCase):
    async def ask(self, answer: httpx.Response | Exception, token: str = MAIN_TOKEN) -> bool:
        def respond(_request: httpx.Request) -> httpx.Response:
            if isinstance(answer, Exception):
                raise answer
            return answer

        @asynccontextmanager
        async def client(*_args: object, **_kwargs: object):  # noqa: ANN202 - stands in for the project's client
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as made:
                yield made

        with patch.object(old_bot, "route_http_client", client):
            return await old_bot.old_bot_listens(token)

    async def test_only_a_webhook_telegram_names_means_the_bot_is_on(self) -> None:
        cases = (
            ({"ok": True, "result": {"url": "https://old.example/index.php"}}, True),
            ({"ok": True, "result": {"url": ""}}, False),
            ({"ok": False, "description": "Unauthorized"}, False),
            ([], False),
        )
        for body, expected in cases:
            with self.subTest(body=body):
                self.assertEqual(await self.ask(httpx.Response(200, json=body)), expected)

    async def test_the_webhook_of_this_install_is_not_the_old_bot(self) -> None:
        settings = MagicMock(webhook_url="https://new.example", webhook_path="/telegram/webhook")
        with patch.object(old_bot, "get_settings", return_value=settings):
            for address, expected in (("https://new.example/telegram/webhook", False), ("https://old.example/telegram/webhook", True)):
                with self.subTest(address=address):
                    self.assertEqual(await self.ask(httpx.Response(200, json={"ok": True, "result": {"url": address}})), expected)

    async def test_an_unreachable_telegram_does_not_block_and_leaves_no_token_in_the_log(self) -> None:
        with self.assertLogs(old_bot.logger, "WARNING") as logs:
            self.assertFalse(await self.ask(httpx.ConnectError(f"https://api.telegram.org/bot{MAIN_TOKEN}/x")))
            self.assertFalse(await self.ask(httpx.Response(200, text="<html>")))
        self.assertNotIn(MAIN_TOKEN, "".join(logs.output))
        self.assertFalse(await self.ask(httpx.Response(500), token=""))


if __name__ == "__main__":
    unittest.main()
