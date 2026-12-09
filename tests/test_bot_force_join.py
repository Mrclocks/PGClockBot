"""With channel membership required, a customer who has not joined sees the join prompt instead of the shop."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from app.services.users import clear_settings_cache, set_setting
from tests.test_shop_entry import SHOP, ShopEntryCase

CHANNEL = "@pgclock_news"


class ForceJoinTests(ShopEntryCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.sim.Session() as session:
            await set_setting(session, "force_join_enabled", "1")
            await set_setting(session, "force_join_channel", CHANNEL)
            await session.commit()
        clear_settings_cache()
        self.membership = AsyncMock(return_value=([CHANNEL], []))
        patcher = patch("app.bot.middlewares.check_force_join_all", self.membership)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def open_shop(self) -> str:
        await self.sim.type(SHOP)
        latest = self.latest()
        return latest.text + " ".join(label for row in latest.inline for label, _ in row)

    async def test_a_customer_who_has_not_joined_is_asked_to_join(self) -> None:
        screen = await self.open_shop()
        self.membership.assert_awaited()
        self.assertNotIn("Economy", screen)
        self.assertTrue(any(data.startswith("forcejoin:") for data in self.callbacks()), self.sim.screen())

    async def test_a_member_reaches_the_shop(self) -> None:
        self.membership.return_value = ([], [])
        self.assertIn("Economy", await self.open_shop())

    async def test_an_unverifiable_membership_also_blocks(self) -> None:
        self.membership.return_value = ([], [CHANNEL])
        self.assertNotIn("Economy", await self.open_shop())

    async def test_tapping_joined_before_joining_keeps_the_prompt(self) -> None:
        await self.open_shop()
        await self.sim._tap(self.latest(), "forcejoin:check")
        self.assertNotIn("عضویت تأیید شد ✅", self.sim.telegram.alerts)
        self.assertTrue(any(data.startswith("forcejoin:") for data in self.callbacks()), self.sim.screen())

    async def test_tapping_joined_after_joining_lets_the_customer_in(self) -> None:
        await self.open_shop()
        self.membership.return_value = ([], [])
        await self.sim._tap(self.latest(), "forcejoin:check")
        self.assertIn("عضویت تأیید شد ✅", self.sim.telegram.alerts)
