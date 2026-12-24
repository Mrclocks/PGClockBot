"""When Telegram cannot be reached, the bot settings tab shows the error without the bot token."""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import httpx

from app.services.link_errors import SHOP_TELEGRAM_ERRORS, TELEGRAM_ERRORS, LinkFault
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

TOKEN_SECRET = "AAHk3vQx9sZr4tW8yLmN2pQ7uV5cB1dE6fG"
BOT_TOKEN = f"123456789:{TOKEN_SECRET}"


def unreachable_telegram() -> AsyncMock:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/getMe"
    return AsyncMock(side_effect=httpx.ConnectError(f"connection refused while requesting {url}"))


class BotTokenStatusTests(RoutesHarness):
    async def open_tab(self, session: dict, path: str) -> str:
        cookie = f"session={self.signer.dumps(session)}; csrf=token"
        with patch.object(httpx.AsyncClient, "get", unreachable_telegram()):
            response = await self.client.request("GET", path, headers={"cookie": cookie})
        self.assertEqual(response.status_code, 200)
        return response.text

    async def test_the_owners_bot_tab_hides_the_token(self) -> None:
        with patch("app.services.setup_wizard.current_setup_values", return_value={"BOT_TOKEN": BOT_TOKEN}):
            page = await self.open_tab(OWNER_SESSION, "/settings?tab=bot")
        self.assertIn(TELEGRAM_ERRORS[LinkFault.REFUSED], page)
        self.assertNotIn(TOKEN_SECRET, page)

    async def test_a_shops_bot_tab_hides_the_token(self) -> None:
        with patch("app.api.shop_settings.reveal_bot_token", return_value=BOT_TOKEN), \
                patch("app.services.authz.can_shop", return_value=True):
            page = await self.open_tab(SHOP_SESSION, "/shop-settings?tab=bot")
        self.assertIn(SHOP_TELEGRAM_ERRORS[LinkFault.REFUSED], page)
        self.assertNotIn(TOKEN_SECRET, page)
