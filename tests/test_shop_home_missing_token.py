"""A shop without a bot token is told once on its home page, by the card that leads to the bot settings."""

from __future__ import annotations

from unittest.mock import patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.services.bot_link import TOKEN_MISSING
from tests.test_update_owner_only import SHOP_SESSION, RoutesHarness

SETUP_CARD = "ربات تلگرام شما هنوز تنظیم نشده"
BANNER = "<strong>اتصال برقرار نیست</strong>"


class MissingTokenNoticeTests(RoutesHarness):
    async def home(self, *, pg_ok: bool) -> str:
        sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        health = {"ok": pg_ok, "error": None if pg_ok else "پنل قطع است", "version": "1", "unchecked": False}

        async def probe(*_args: object, **_kwargs: object) -> dict:
            return health

        with patch("app.api.home_pages.SessionLocal", sessions), patch("app.api.home_pages._safe_pg_health", probe):
            response = await self.call(SHOP_SESSION, "GET", "/home/body")
        self.assertEqual(response.status_code, 200)
        return response.text

    async def test_only_the_card_with_the_settings_button_reports_it(self) -> None:
        page = await self.home(pg_ok=True)
        self.assertEqual(page.count(SETUP_CARD), 1)
        self.assertIn('href="/shop-settings?tab=bot"', page)
        self.assertNotIn(BANNER, page)

    async def test_the_status_row_names_the_state_in_two_words(self) -> None:
        # The whole sentence does not fit beside the name on a phone and ran out of the card.
        page = await self.home(pg_ok=True)
        row = page[page.index('class="hub-value"'):]
        self.assertIn("تنظیم نشده", row[:200])
        self.assertNotIn(TOKEN_MISSING, page)

    async def test_another_broken_link_is_still_announced_without_repeating_the_token(self) -> None:
        page = await self.home(pg_ok=False)
        self.assertEqual(page.count(SETUP_CARD), 1)
        banner = page[page.index(BANNER):page.index("بررسی</a>", page.index(BANNER))]
        self.assertIn("پنل قطع است", banner)
        self.assertNotIn(TOKEN_MISSING, banner)
