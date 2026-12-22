"""The service cleanup rule in the bots: one tap or one number at a time, confirmed before deleting starts."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.service_cleanup import CleanupPolicy, load_policy
from app.services.users import clear_settings_cache
from tests.chat_sim import ChatSim

SHOP, OTHER = 900, 901


class CleanupRuleBotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(7720)
        self.addAsyncCleanup(self.sim.stop)

    async def open_shop(self, permissions: str = "dashboard,service_cleanup") -> None:
        await self.sim.start_shop(staff=True)
        await self.sim.grant_shop(permissions)
        async with self.sim.Session() as session:
            session.add(BotUser(id=OTHER, telegram_id=9901, referral_code="o", role="reseller"))
            await session.commit()
        await self.sim.type("/start")

    def last(self):
        return [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]

    def data(self) -> list[str]:
        return [data for row in self.last().inline for _text, data in row]

    async def tap(self, data: str) -> None:
        await self.sim._tap(self.last(), data)

    async def policy(self, shop: int | None = SHOP) -> CleanupPolicy:
        clear_settings_cache()
        async with self.sim.Session() as session:
            return await load_policy(session, shop_id=shop)

    async def test_switching_a_deletion_on_is_confirmed_first_and_stays_in_this_shop(self) -> None:
        await self.open_shop()
        await self.tap("scl:h")
        await self.tap("scr:h")
        self.assertNotIn("scr:s:time:1", self.data())
        await self.tap("scr:c:time")
        self.assertIn("حذف می‌شوند", self.last().text)
        self.assertFalse((await self.policy()).time_on)
        await self.tap("scr:s:time:1")
        first = await self.policy()
        self.assertTrue(first.time_on)
        self.assertFalse(first.volume_on)
        await self.tap("scr:s:time:1")
        self.assertEqual((await self.policy()).time_enabled_at, first.time_enabled_at)
        for shop in (OTHER, None):
            self.assertFalse((await self.policy(shop)).time_on)
        await self.tap("scr:s:time:0")
        self.assertFalse((await self.policy()).time_on)

    async def test_days_are_picked_or_typed_and_the_rest_of_the_rule_stays(self) -> None:
        await self.open_shop()
        await self.tap("scr:h")
        await self.tap("wz:scr_time:go")
        await self.sim.tap("۱۴ روز")
        await self.finish()
        await self.tap("scr:h")
        await self.tap("wz:scr_vol:go")
        await self.sim.type("۴۵")
        await self.finish()
        await self.tap("scr:h")
        await self.tap("wz:scr_w2:go")
        await self.sim.tap("🔕 خاموش (۰)")
        await self.finish()
        policy = await self.policy()
        self.assertEqual((policy.time_days, policy.volume_days, policy.warn_first, policy.warn_last), (14, 45, 3, 0))

    async def finish(self) -> None:
        confirm = next((data for data in self.data() if data.startswith("wz:") and data.endswith(":ok")), None)
        if confirm:
            await self.tap(confirm)

    async def test_a_warning_later_than_the_deletion_is_refused(self) -> None:
        await self.open_shop()
        await self.tap("scr:h")
        await self.tap("wz:scr_w1:go")
        await self.sim.type("30")
        await self.finish()
        self.assertEqual((await self.policy()).warn_first, 3)

    async def test_without_the_permission_nothing_opens_or_changes(self) -> None:
        await self.open_shop("dashboard,orders")
        for data in ("scr:h", "scr:c:time", "scr:s:time:1", "wz:scr_time:go"):
            with self.subTest(data=data):
                self.sim.telegram.alerts.clear()
                await self.tap(data)
                self.assertEqual(self.sim.telegram.alerts, [feedback.NO_ACCESS])
        self.assertFalse((await self.policy()).time_on)

    async def test_the_owner_changes_the_platform_rule(self) -> None:
        await self.sim.start(owner=True)
        await self.sim.type("/start")
        await self.tap("scl:h")
        self.assertIn("scr:h", self.data())
        await self.tap("scr:s:volume:1")
        self.assertTrue((await self.policy(None)).volume_on)


if __name__ == "__main__":
    unittest.main()
