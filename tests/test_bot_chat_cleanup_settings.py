"""The chat switches of the web «پاک‌سازی چت» card, edited from the owner and shop bots.

Each bot keeps its own copy: the owner's switch changes the platform bot, a shop's switch only
that shop's bot.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers import admin_settings, reseller_settings
from app.db.models import Base, BotUser
from app.services.chat_cleanup_config import (
    BOT_FIELDS,
    KEY_ENABLED,
    KEY_PERSISTENT_MENU,
    is_chat_cleanup_on,
    is_menu_keyboard_persistent,
)
from app.services.users import clear_settings_cache, get_all_settings, set_setting
from tests.postgres_support import scoped_async_engine

SHOP_A, SHOP_B = 71, 72


class ChatSectionTests(unittest.TestCase):
    def test_both_bots_offer_the_three_switches_under_menu_appearance(self) -> None:
        keys = [key for key, _label, _kind in BOT_FIELDS]
        for sections in (admin_settings.SECTIONS, reseller_settings.SECTIONS):
            subs = {sub[0]: sub[2] for sub in sections["menu"]["subs"]}
            self.assertEqual([field[0] for field in subs["chat"]], keys)
            self.assertTrue(all(field[2] == "toggle" for field in subs["chat"]))


class ChatSwitchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            session.add_all([
                BotUser(id=SHOP_A, telegram_id=9071, referral_code="ca", role="reseller"),
                BotUser(id=SHOP_B, telegram_id=9072, referral_code="cb", role="reseller"),
            ])
            await session.commit()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_owner_switch_turns_platform_cleanup_off_and_back_on(self) -> None:
        async with self.sessions() as session:
            # Platform defaults are seeded at startup; this is the seeded «on».
            await set_setting(session, KEY_ENABLED, "1")
            self.assertIsNone(await admin_settings._flip_setting(session, KEY_ENABLED))
            self.assertFalse(is_chat_cleanup_on(await get_all_settings(session)))
            await admin_settings._flip_setting(session, KEY_ENABLED)
            self.assertTrue(is_chat_cleanup_on(await get_all_settings(session)))

    async def test_shop_switch_changes_only_the_authenticated_shop(self) -> None:
        callback = MagicMock(data=f"res:st:tog:{KEY_PERSISTENT_MENU}", answer=AsyncMock(), message=MagicMock())
        async with self.sessions() as session:
            with (
                patch.object(reseller_settings, "_gate", AsyncMock(return_value=(SimpleNamespace(user_id=SHOP_A), None))),
                patch.object(reseller_settings, "_render_sub", AsyncMock()),
            ):
                await reseller_settings.settings_toggle(callback, session, SimpleNamespace(id=1))
            self.assertTrue(is_menu_keyboard_persistent(await get_all_settings(session, reseller_id=SHOP_A)))
            self.assertFalse(is_menu_keyboard_persistent(await get_all_settings(session, reseller_id=SHOP_B)))
            self.assertFalse(is_menu_keyboard_persistent(await get_all_settings(session)))


if __name__ == "__main__":
    unittest.main()
