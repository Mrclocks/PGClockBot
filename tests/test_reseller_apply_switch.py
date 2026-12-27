"""«درخواست نمایندگی» has one state for the settings page and the menu editor, and its rules belong to the owner."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.reply_keyboards import customer_menu_order
from app.db.models import ResellerSetting, Setting
from app.services.users import clear_settings_cache, get_all_settings
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

PAGE = "/resellers/settings?section=request"
SAVE = "/resellers/settings/apply"
SWITCH = 'name="show_reseller_apply"'


class SettingsHarness(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)

    async def request(self, who: dict, method: str, path: str, data: dict | None = None):
        headers = {
            "cookie": f"session={self.signer.dumps(who)}; csrf=token", "x-csrf-token": "token", "origin": "http://panel.test",
        }
        return await self.client.request(method, path, headers=headers, data=data)


class ApplySwitchTests(SettingsHarness):
    async def stored(self, key: str) -> str | None:
        async with self.Session() as session:
            return await session.scalar(select(Setting.value).where(Setting.key == key))

    async def offered(self) -> bool:
        async with self.Session() as session:
            return "reseller_apply" in customer_menu_order(await get_all_settings(session))

    async def switch_is_on(self) -> bool:
        page = (await self.request(OWNER_SESSION, "GET", PAGE)).text
        tag = page[page.rindex("<", 0, page.index(SWITCH)):]
        return " checked" in tag[: tag.index(">")]

    async def save(self, *, on: bool) -> None:
        reply = await self.request(OWNER_SESSION, "POST", SAVE, {"show_reseller_apply": "1"} if on else {})
        self.assertEqual(reply.status_code, 303, reply.text[:300])
        self.assertIn("ok=", reply.headers["location"])

    async def test_the_switch_brings_back_a_button_taken_off_the_menu(self) -> None:
        await self.request(OWNER_SESSION, "POST", "/settings?tab=menu", {"menu_order": "wallet,shop"})
        self.assertFalse(await self.switch_is_on())
        await self.save(on=True)
        self.assertTrue(await self.offered())
        self.assertTrue(await self.switch_is_on())
        self.assertEqual(await self.stored("menu_order"), "wallet,shop,reseller_apply")

    async def test_switching_it_off_takes_it_off_the_menu_and_keeps_the_rest(self) -> None:
        await self.request(OWNER_SESSION, "POST", "/settings?tab=menu", {"menu_order": "wallet,reseller_apply,shop"})
        await self.save(on=False)
        self.assertFalse(await self.offered())
        self.assertEqual(await self.stored("menu_order"), "wallet,shop")

    async def test_saving_the_page_again_leaves_the_place_of_the_button(self) -> None:
        await self.request(OWNER_SESSION, "POST", "/settings?tab=menu", {"menu_order": "reseller_apply,wallet,shop"})
        await self.save(on=True)
        await self.request(OWNER_SESSION, "POST", "/resellers/panel-url", {"reseller_panel_base_url": "https://p.example"})
        self.assertEqual(await self.stored("menu_order"), "reseller_apply,wallet,shop")

    async def test_no_one_but_the_owner_saves_the_page(self) -> None:
        for who in (SHOP_SESSION, {"role": "admin", "username": "x"}):
            with self.subTest(who=who):
                for path in (SAVE, "/resellers/panel-url", "/resellers/settings/miniapps"):
                    reply = await self.request(who, "POST", path, {
                        "reseller_panel_base_url": "https://evil.example", "miniapp_shops_enabled": "1",
                    })
                    self.assertNotIn("ok=", reply.headers.get("location", ""))
        self.assertFalse(await self.stored("reseller_panel_base_url"))
        self.assertNotEqual(await self.stored("miniapp_shops_enabled"), "1")
        self.assertTrue(await self.offered())


class ResellerTermsTests(SettingsHarness):
    async def test_only_the_owner_has_rules_for_buying_a_reseller_plan(self) -> None:
        owner = await self.request(OWNER_SESSION, "GET", PAGE)
        shop = await self.request(SHOP_SESSION, "GET", "/shop-settings?tab=limits")
        self.assertIn("terms_buy_reseller_text", owner.text)
        self.assertEqual(shop.status_code, 200)
        self.assertIn("terms_buy_user_text", shop.text)
        self.assertNotIn("terms_buy_reseller", shop.text)

    async def test_a_shop_cannot_store_them(self) -> None:
        await self.request(SHOP_SESSION, "POST", "/shop-settings?tab=limits", {
            "s_terms_buy_reseller_enabled": "1", "s_terms_buy_reseller_text": "x", "s_terms_buy_user_text": "y",
        })
        async with self.Session() as session:
            rows = dict((await session.execute(select(ResellerSetting.key, ResellerSetting.value).where(
                ResellerSetting.reseller_user_id == 5))).tuples().all())
        self.assertNotEqual(rows.get("terms_buy_reseller_text"), "x")
        self.assertNotEqual(rows.get("terms_buy_reseller_enabled"), "1")
        self.assertIn("y", rows["terms_buy_user_text"])
