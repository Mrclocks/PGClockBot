"""Shared feature screens in a shop's own bot open for a shop that holds the permission, and only then."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from app.services import bot_feedback_texts as feedback
from tests.chat_sim import ChatSim

SCREENS = {"service_cleanup": "scl:h", "orders_purge": "opg:h"}


class ShopFeatureScreenTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(7730)
        self.addAsyncCleanup(self.sim.stop)
        await self.sim.start_shop(staff=True)

    async def opened(self, data: str) -> bool:
        await self.sim.type("/start")
        self.sim.telegram.alerts.clear()
        shown = [message for message in self.sim.telegram.visible() if message.from_bot][-1]
        await self.sim._tap(shown, data)
        return feedback.NO_ACCESS not in self.sim.telegram.alerts

    async def test_each_screen_opens_with_its_permission(self) -> None:
        for permission, data in SCREENS.items():
            with self.subTest(permission=permission):
                await self.sim.grant_shop(f"dashboard,{permission}")
                self.assertTrue(await self.opened(data))

    async def test_each_screen_stays_closed_without_it(self) -> None:
        await self.sim.grant_shop("dashboard,orders")
        for permission, data in SCREENS.items():
            with self.subTest(permission=permission):
                self.assertFalse(await self.opened(data))


if __name__ == "__main__":
    unittest.main()
