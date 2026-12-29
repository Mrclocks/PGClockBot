"""The shop panel driven through a real shop bot: doors, back buttons, one screen and the home text."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from tests.chat_sim import ChatSim, Shown

SHOP_PANEL = "🤝 پنل نماینده"
# Customer tickets are a door of their own, beside the customers group.
DOORS = [
    "nv:res:grp:customers",
    "nv:res:ra:res_tickets",
    "nv:res:grp:sales",
    "nv:res:grp:rewards",
    "nv:res:grp:reports",
    "nv:res:grp:account",
    "inb:l",
    "nv:res:ra:res_settings",
]


class _ShopFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(5402)
        await self.sim.start_shop(staff=True)
        self.addAsyncCleanup(self.sim.stop)
        patcher = patch("app.bot.auth.is_bot_owner_principal", AsyncMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        await self.sim.type("/start")
        self.menu = self.sim.telegram.keyboard

    def panel(self) -> Shown:
        return [m for m in self.sim.telegram.visible() if m.from_bot and m.keyboard is None][-1]

    def title(self) -> str:
        return self.panel().text.splitlines()[0]

    def callbacks(self) -> list[str]:
        return [data for row in self.panel().inline for _text, data in row]

    async def press(self, data: str) -> None:
        self.assertIn(data, self.callbacks(), self.sim.screen())
        await self.sim._tap(self.panel(), data)

    async def open(self, *path: str) -> None:
        await self.sim.type(SHOP_PANEL)
        for data in path:
            await self.press(data)

    async def back(self) -> None:
        backs = [data for row in self.panel().inline for text, data in row if "بازگشت" in text]
        self.assertTrue(backs, self.sim.screen())
        await self.press(backs[-1])

    def assert_one_screen(self) -> None:
        self.assertEqual(len(self.sim.telegram.keyboard_carriers()), 1, self.sim.screen())
        self.assertEqual(self.sim.telegram.keyboard, self.menu, self.sim.screen())


class ShopHomeTests(_ShopFlow):
    async def test_the_home_shows_title_caption_and_today_then_the_doors(self) -> None:
        await self.open()
        lines = self.panel().text.splitlines()
        self.assertIn("پنل نماینده", lines[0])
        self.assertIn("یک بخش را انتخاب کنید.", lines[2])
        self.assertIn("امروز", "\n".join(lines[3:]))
        self.assertEqual(self.callbacks(), ["cmd:s", "cmd:h", *DOORS, "menu:home"])

    async def test_every_door_returns_to_the_shop_home(self) -> None:
        for door in DOORS:
            with self.subTest(door=door):
                await self.open(door)
                await self.back()
                self.assert_one_screen()
                self.assertIn("پنل نماینده", self.title())

    async def test_a_group_button_of_an_earlier_release_opens_the_home(self) -> None:
        await self.open()
        await self.sim._tap(self.panel(), "nv:res:grp:daily")
        self.assert_one_screen()
        self.assertIn("پنل نماینده", self.title())


    async def test_the_removed_entries_still_open_from_older_messages(self) -> None:
        await self.open()
        await self.sim._tap(self.panel(), "nv:res:grp:reps")
        self.assertIn("پنل نماینده", self.title())
        await self.sim._tap(self.panel(), "nv:res:ra:res_stats")
        self.assert_one_screen()
        self.assertIn("آمار", self.panel().text)
        await self.back()
        self.assertIn("گزارش‌ها", self.title())


class ShopGroupTests(_ShopFlow):
    async def test_every_screen_of_a_group_returns_to_that_group(self) -> None:
        for door in [door for door in DOORS if door.startswith("nv:res:grp:")]:
            await self.open(door)
            group_title = self.title()
            leaves = [data for row in self.panel().inline for text, data in row if "بازگشت" not in text]
            for leaf in leaves:
                with self.subTest(group=door, leaf=leaf):
                    await self.open(door, leaf)
                    await self.back()
                    self.assert_one_screen()
                    self.assertEqual(self.title(), group_title)

    async def test_the_shop_owner_opens_user_behaviour_under_its_button_title(self) -> None:
        await self.open("nv:res:grp:reports", "fnl:v")
        self.assertIn("🧭 رفتار کاربران", self.title())


class PlatformBotShopOwnerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from app.db.models import BotUser, ResellerProfile

        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(5403)
        await self.sim.start(owner=False)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            session.add(BotUser(id=700, telegram_id=5403, referral_code="r700", full_name="R", role="reseller"))
            await session.flush()
            session.add(ResellerProfile(id=70, user_id=700, is_active=True, bot_permissions="dashboard"))
            await session.commit()
        await self.sim.type("/start")

    def panel(self) -> Shown:
        return [m for m in self.sim.telegram.visible() if m.from_bot and m.keyboard is None][-1]

    async def test_the_access_card_returns_to_the_shop_owner_screen(self) -> None:
        await self.sim.type(SHOP_PANEL)
        await self.sim._tap(self.panel(), "nv:res:ra:reseller_creds")
        backs = [data for row in self.panel().inline for text, data in row if "بازگشت" in text]
        await self.sim._tap(self.panel(), backs[-1])
        self.assertEqual(len(self.sim.telegram.keyboard_carriers()), 1, self.sim.screen())
        self.assertIn("پنل نماینده", self.panel().text.splitlines()[0])
        self.assertIn("nv:res:ra:reseller_creds", [data for row in self.panel().inline for _t, data in row])


if __name__ == "__main__":
    unittest.main()
