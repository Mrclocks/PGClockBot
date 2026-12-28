"""«خرید» leaves the main menu when the owner hides it, from the web and the bot; buying itself stays open."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import unquote

from app.bot import keyboards as kb
from app.bot.handlers import admin_settings, reseller_settings
from app.services.main_menu_items import TEXT_LAST_STANDING
from app.services.representative_settings import save_apply_switch
from app.services.shop_menu_order import CHILD_ITEM
from app.services.shop_bundle import export_shop_bundle, import_shop_bundle
from app.services.users import clear_settings_cache, get_all_settings, set_settings_bulk
from tests.test_custom_service_name_web_setting import SHOP_ID, CustomServiceNameHarness
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION

PAGES = {None: (OWNER_SESSION, "/settings?tab=menu"), SHOP_ID: (SHOP_SESSION, "/shop-settings/menu-layout")}


class HideShopTests(CustomServiceNameHarness):
    async def _ui(self, shop_id: int | None) -> dict[str, str]:
        clear_settings_cache()
        async with self.sessions() as session:
            return await get_all_settings(session, reseller_id=shop_id or 0)

    async def _order(self, shop_id: int | None) -> list[str]:
        # «خرید پنل فروش» stays listed until a shop hides it (test_shop_child_button); these tests are about «خرید».
        return [key for key in kb._menu_order(await self._ui(shop_id)) if key != CHILD_ITEM]

    async def test_each_web_page_hides_it_in_its_own_bot_only_and_shows_it_again(self) -> None:
        for shop_id, other in ((None, SHOP_ID), (SHOP_ID, None)):
            with self.subTest(shop_id=shop_id):
                session, path = PAGES[shop_id]
                await self.form(session, path, {"menu_order": "wallet,support"})
                self.assertEqual(await self._order(shop_id), ["wallet", "support"])
                self.assertIn("shop", await self._order(other))
                page = (await self.call(session, "GET", path.replace("/menu-layout", "?tab=menu"))).text
                active, pool = page.split('id="active-list"', 1)[1].split('id="pool-list"', 1)
                self.assertNotIn('data-key="shop"', active)
                self.assertIn('data-key="shop"', pool)
                await self.form(session, path, {"menu_order": "wallet,support,shop"})
                self.assertEqual(await self._order(shop_id), ["wallet", "support", "shop"])

    async def test_an_order_that_leaves_some_customers_without_a_button_is_refused(self) -> None:
        for session, path in PAGES.values():
            with self.subTest(path=path):
                response = await self.form(session, path, {"menu_order": "services,loyalty"})
                location = unquote(response.headers["location"])
                self.assertIn(TEXT_LAST_STANDING, location)
                self.assertNotIn("saved=1", location)
        self.assertEqual((await self._order(None))[0], "shop")
        self.assertEqual((await self._order(SHOP_ID))[0], "shop")

    async def test_other_switches_of_the_menu_keep_the_choice(self) -> None:
        async with self.sessions() as session:
            await set_settings_bulk(session, {"menu_order": "wallet,support", "show_shop": "0"})
            await save_apply_switch(
                session, shown=True, catalog=kb.DEFAULT_MENU_ORDER, show_flags=kb.sync_show_flags_for_order
            )
        self.assertEqual(await self._order(None), ["wallet", "support", "reseller_apply"])

    async def test_the_apply_switch_does_not_hide_shop_from_an_older_order(self) -> None:
        async with self.sessions() as session:
            await set_settings_bulk(session, {"menu_order": "wallet,support"})
            await save_apply_switch(
                session, shown=True, catalog=kb.DEFAULT_MENU_ORDER, show_flags=kb.sync_show_flags_for_order
            )
        self.assertEqual(await self._order(None), ["shop", "wallet", "support", "reseller_apply"])

    async def test_a_copied_shop_keeps_it_hidden(self) -> None:
        async with self.sessions() as session:
            await set_settings_bulk(session, {"menu_order": "wallet,support", "show_shop": "0"})
            bundle = await export_shop_bundle(session, reseller_id=0)
            await import_shop_bundle(session, bundle, reseller_id=SHOP_ID)
        self.assertEqual(await self._order(SHOP_ID), ["wallet", "support"])

    async def test_the_bot_settings_hide_move_and_refuse(self) -> None:
        async def owner(handler, data: str) -> MagicMock:
            callback = MagicMock(data=data, answer=AsyncMock())
            clear_settings_cache()
            async with self.sessions() as session:
                with patch.object(admin_settings, "_ensure_settings_actor", AsyncMock(return_value=True)), patch.object(
                    admin_settings, "_render_menu_order", AsyncMock()
                ):
                    await handler(callback, session, MagicMock(id=1, role="admin"))
            return callback

        async with self.sessions() as session:
            await set_settings_bulk(session, {"menu_order": "shop,wallet,services"})
        await owner(admin_settings.menu_item_visibility, "adm:st:menu:vis:shop:0")
        self.assertEqual(await self._order(None), ["wallet", "services"])
        await owner(admin_settings.menu_reorder, "adm:st:menu:dn:0")
        self.assertEqual(await self._order(None), ["services", "wallet"])
        refused = await owner(admin_settings.menu_item_visibility, "adm:st:menu:vis:wallet:0")
        self.assertTrue(refused.answer.await_args.kwargs["show_alert"])
        self.assertEqual(await self._order(None), ["services", "wallet"])

    async def test_a_representative_hides_it_from_the_bot(self) -> None:
        clear_settings_cache()
        callback = MagicMock(data="res:st:menu:rm:shop", answer=AsyncMock())
        async with self.sessions() as session:
            with (
                patch.object(reseller_settings, "_gate", AsyncMock(return_value=(MagicMock(user_id=SHOP_ID), None))),
                patch.object(reseller_settings, "_render_menu_order", AsyncMock()),
            ):
                await reseller_settings.menu_order_edit(callback, session, MagicMock(id=SHOP_ID))
        self.assertNotIn("shop", await self._order(SHOP_ID))
        self.assertIn("shop", await self._order(None))

    async def test_a_button_left_on_an_old_keyboard_still_opens_the_shop(self) -> None:
        async with self.sessions() as session:
            await set_settings_bulk(session, {"menu_order": "wallet,support", "show_shop": "0"})
        ui = await self._ui(None)
        shown = [b.text for row in kb.main_reply_keyboard("user", ui=ui).keyboard for b in row]
        label = ui["btn_shop"].strip()
        self.assertNotIn(label, shown)
        self.assertEqual(kb.reply_action_map("user", ui=ui)[label], kb.REPLY_ACTION_SHOP)


if __name__ == "__main__":
    unittest.main()
