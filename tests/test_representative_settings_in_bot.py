"""The owner's bot sets the addresses sent to representatives and reads zero capacities again, as the web does."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import unquote

from sqlalchemy.exc import OperationalError

from app.bot.handlers import representative_capacity_bot as capacity
from app.bot.handlers.reseller_package import change_button
from app.bot.renewal_keyboards import renewal_keyboard
from app.services.representative_addresses import BAD_ADDRESS, PANEL_KEY, PG_PANEL_KEY, clean_panel_address, clean_pg_panel_address
from app.services.reseller_capacity_repair import RepairReport, repair_summary
from app.services.users import SETTING_GROUPS, clear_settings_cache, get_setting, set_setting
from tests.chat_sim import ChatSim
from tests.test_reseller_apply_switch import SettingsHarness
from tests.test_update_owner_only import OWNER_SESSION

OWNER_TG = 6977
REPAIR = "app.bot.handlers.representative_capacity_bot.repair_current_capacity_snapshots"
HOSTILE = (
    "سلام", "salam", "javascript://x.example/%0aalert(1)", "ftp://x.example", "https://u:p@x.example",
    "https://x.example/<b>", "https://a b.example", "https://x.example:99999", "https://", "https://x." + "e" * 400,
)


class AddressRuleTests(unittest.TestCase):
    def test_an_address_is_kept_and_gets_its_scheme(self) -> None:
        self.assertEqual(clean_panel_address(" panel.example.com:9000/ "), "https://panel.example.com:9000")
        self.assertEqual(clean_pg_panel_address("https://pg.example/dashboard/?x=1#y"), "https://pg.example/dashboard")
        self.assertEqual((clean_panel_address(""), clean_pg_panel_address(" ")), ("", ""))

    def test_what_no_one_could_open_is_refused(self) -> None:
        for clean in (clean_panel_address, clean_pg_panel_address):
            for raw in HOSTILE:
                with self.subTest(raw=raw[:40]), self.assertRaises(ValueError):
                    clean(raw)


class SharedWordsTests(unittest.TestCase):
    def test_the_change_button_is_the_same_for_a_customer_and_a_representative(self) -> None:
        choices = MagicMock(categories=[], options=[], relations={})
        rows = renewal_keyboard(1, choices, {}, {}, plan_change=True).inline_keyboard
        self.assertEqual(rows[0][0].text, change_button().text)

    def test_the_switch_of_each_terms_says_whose_terms_it_is(self) -> None:
        from app.bot.handlers import admin_settings, reseller_settings

        web = {field[0]: field[1] for fields in SETTING_GROUPS.values() for field in fields}
        for fields in (admin_settings.FIELDS, reseller_settings.FIELDS):
            for key in fields:
                if key.startswith("terms_") and not key.endswith("_btn"):
                    with self.subTest(key=key):
                        self.assertEqual(fields[key][1], web[key])


class WebAddressTests(SettingsHarness):
    async def test_a_bad_address_is_refused_and_nothing_is_saved(self) -> None:
        reply = await self.request(OWNER_SESSION, "POST", "/resellers/panel-url", {
            PANEL_KEY: "https://good.example", PG_PANEL_KEY: "javascript://x.example",
        })
        self.assertIn(BAD_ADDRESS, unquote(reply.headers["location"]))
        self.assertFalse(await self.stored(PANEL_KEY))


class BotCase(unittest.IsolatedAsyncioTestCase):
    owner = True

    async def asyncSetUp(self) -> None:
        limited = patch("app.bot.middlewares._rate_limited", return_value=False)
        limited.start()
        self.addCleanup(limited.stop)
        self.sim = ChatSim(OWNER_TG)
        await self.sim.start(owner=self.owner)
        self.addAsyncCleanup(self.sim.stop)
        await self.sim.type("/start")

    def last(self):
        return [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]

    def callbacks(self) -> list[str]:
        return [data for row in self.last().inline for _text, data in row]

    async def setting(self, key: str) -> str:
        clear_settings_cache()
        async with self.sim.Session() as session:
            return await get_setting(session, key)


class OwnerBotTests(BotCase):
    async def test_an_address_is_typed_checked_and_put_back_with_one_tap(self) -> None:
        await self.sim._tap(self.last(), "adm:st:sub:resellers:miniapp_shops")
        self.assertIn(f"adm:st:edit:{PG_PANEL_KEY}", self.callbacks())
        await self.sim._tap(self.last(), f"adm:st:edit:{PANEL_KEY}")
        await self.sim.type("سلام")
        self.assertFalse(await self.setting(PANEL_KEY))
        await self.sim.type("panel.example.com")
        self.assertEqual(await self.setting(PANEL_KEY), "https://panel.example.com")
        await self.sim._tap(self.last(), f"adm:st:edit:{PANEL_KEY}")
        await self.sim.tap("↩️ نشانی پیش‌فرض")
        self.assertEqual(await self.setting(PANEL_KEY), "")

    async def test_the_sync_asks_first_then_says_the_result(self) -> None:
        report = RepairReport(fixed=3, unreadable=1)
        with patch(REPAIR, AsyncMock(return_value=report)) as repair:
            await self.sim._tap(self.last(), capacity.BACK)
            self.assertIn(capacity.ROOT, self.callbacks())
            await self.sim._tap(self.last(), capacity.ROOT)
            self.assertIn(capacity.RUN, self.callbacks())
            repair.assert_not_awaited()
            await self.sim._tap(self.last(), capacity.RUN)
            repair.assert_awaited_once()
        self.assertIn(repair_summary(report), self.last().text)

    async def test_a_failed_sync_shows_a_safe_message(self) -> None:
        with patch(REPAIR, AsyncMock(side_effect=OperationalError("secret sql", {}, Exception("x")))):
            await self.sim._tap(self.last(), capacity.RUN)
        self.assertIn("انجام نشد", self.last().text)
        self.assertNotIn("secret", self.last().text)


class CustomerBotTests(BotCase):
    owner = False

    async def test_a_customer_can_do_neither(self) -> None:
        async with self.sim.Session() as session:
            await set_setting(session, PANEL_KEY, "https://kept.example")
            await session.commit()
        with patch(REPAIR, AsyncMock()) as repair:
            for data in (capacity.ROOT, capacity.RUN, f"adm:st:edit:{PANEL_KEY}"):
                await self.sim._tap(self.last(), data)
            repair.assert_not_awaited()
        await self.sim.type("https://evil.example")
        self.assertEqual(await self.setting(PANEL_KEY), "https://kept.example")


if __name__ == "__main__":
    unittest.main()
