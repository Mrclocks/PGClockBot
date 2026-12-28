"""The owner's settings tree: one place per setting, the menu editor first, old buttons still open."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app.bot.handlers import admin_settings
from app.bot.nav_inline import admin_settings_hub_keyboard
from app.services.settings_button_labels import feature_button_subs

OWNER = SimpleNamespace(id=7, telegram_id=7)


def _field_keys(sections: dict) -> list[tuple[str, str]]:
    return [
        (key, sec_id)
        for sec_id, sec in sections.items()
        if sec.get("kind") != "labels"
        for sub in sec.get("subs") or []
        if isinstance(sub[2], list)
        for key, *_ in sub[2]
    ]


class SettingsTreeTests(unittest.TestCase):
    def test_the_menu_editor_sits_right_under_search(self) -> None:
        rows = admin_settings_hub_keyboard({}).inline_keyboard
        self.assertEqual(rows[0][0].callback_data, "cmd:hs")
        self.assertEqual([b.callback_data for b in rows[1]], ["ed:a:h"])

    def test_no_setting_sits_in_two_sections(self) -> None:
        seen: dict[str, str] = {}
        for key, sec_id in _field_keys(admin_settings.SECTIONS):
            self.assertNotIn(key, seen, f"{key} in {sec_id} and {seen.get(key)}")
            seen[key] = sec_id

    def test_button_texts_live_only_in_the_button_texts_section(self) -> None:
        keys = {key for key, _sec in _field_keys(admin_settings.SECTIONS)}
        self.assertFalse({key for key in keys if key.startswith("btn_")})
        moved = {key for _sub, _title, fields in feature_button_subs(include_platform=True) for key, *_ in fields}
        self.assertTrue(moved)

    def test_the_shop_never_gets_the_platform_only_terms_button(self) -> None:
        platform = {key for _s, _t, fields in feature_button_subs(include_platform=True) for key, *_ in fields}
        shop = {key for _s, _t, fields in feature_button_subs(include_platform=False) for key, *_ in fields}
        self.assertLess(shop, platform)


class LegacyButtonTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_group_buttons_open_the_section_they_became(self) -> None:
        for data, section in (("adm:st:grp:buy", "buy"), ("adm:st:grp:help", "support")):
            with self.subTest(data=data):
                callback = MagicMock(data=data, answer=AsyncMock())
                with (
                    patch.object(admin_settings, "_ensure_settings_actor", AsyncMock(return_value=True)),
                    patch.object(admin_settings, "_is_admin", return_value=True),
                    patch.object(admin_settings, "_render_section", AsyncMock()) as render,
                ):
                    await admin_settings.settings_legacy_group(callback, MagicMock(), OWNER)
                self.assertEqual(render.await_args.args[2], section)

    async def test_a_non_admin_cannot_open_an_old_group(self) -> None:
        callback = MagicMock(data="adm:st:grp:buy", answer=AsyncMock())
        with (
            patch.object(admin_settings, "_ensure_settings_actor", AsyncMock(return_value=True)),
            patch.object(admin_settings, "_is_admin", return_value=False),
            patch.object(admin_settings, "_render_section", AsyncMock()) as render,
        ):
            await admin_settings.settings_legacy_group(callback, MagicMock(), OWNER)
        render.assert_not_awaited()


class MenuVisibilityTests(unittest.IsolatedAsyncioTestCase):
    async def _tap(self, data: str, *, admin: bool = True) -> tuple[AsyncMock, AsyncMock]:
        callback = MagicMock(data=data, answer=AsyncMock())
        with (
            patch.object(admin_settings, "_ensure_settings_actor", AsyncMock(return_value=True)),
            patch.object(admin_settings, "_is_admin", return_value=admin),
            patch.object(admin_settings, "get_all_settings", AsyncMock(return_value={"menu_order": "shop,services"})),
            patch.object(admin_settings, "set_menu_item_shown", AsyncMock()) as save,
            patch.object(admin_settings, "_render_menu_order", AsyncMock()) as render,
        ):
            await admin_settings.menu_item_visibility(callback, MagicMock(), OWNER)
        return save, render

    async def test_a_tap_shows_the_item_in_the_platform_menu(self) -> None:
        save, render = await self._tap("adm:st:menu:vis:wallet:1")
        kwargs = save.await_args.kwargs
        self.assertEqual((kwargs["key"], kwargs["shown"]), ("wallet", True))
        self.assertIsNone(save.await_args.args[1].shop_id)
        render.assert_awaited_once()

    async def test_a_tap_hides_the_item(self) -> None:
        save, _render = await self._tap("adm:st:menu:vis:services:0")
        self.assertFalse(save.await_args.kwargs["shown"])

    async def test_a_non_admin_cannot_change_the_menu(self) -> None:
        save, render = await self._tap("adm:st:menu:vis:wallet:1", admin=False)
        save.assert_not_awaited()
        render.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()


class ShopSettingsTreeTests(unittest.IsolatedAsyncioTestCase):
    def test_no_shop_setting_sits_in_two_sections_and_button_texts_stay_in_labels(self) -> None:
        from app.bot.handlers import reseller_settings

        seen: dict[str, str] = {}
        for key, sec_id in _field_keys(reseller_settings.SECTIONS):
            self.assertNotIn(key, seen, f"{key} in {sec_id} and {seen.get(key)}")
            self.assertFalse(key.startswith("btn_"), key)
            seen[key] = sec_id

    async def test_the_shop_appearance_screen_offers_the_editor_colours_and_texts_first(self) -> None:
        from app.bot.handlers import reseller_settings

        for enabled in (True, False):
            with (
                self.subTest(editor=enabled),
                patch.object(reseller_settings, "is_editor_enabled", AsyncMock(return_value=enabled)),
            ):
                _text, markup = await reseller_settings._section_panel(MagicMock(), "menu", 5)
            data = [b.callback_data for row in markup.inline_keyboard for b in row]
            self.assertEqual("ed:r:h" in data, enabled)
            self.assertIn("bcl:r:g", data)
            self.assertIn("res:st:sec:labels", data)
            self.assertIn("res:st:sub:menu:order", data)

    async def test_a_shop_cannot_show_the_platform_only_reseller_button(self) -> None:
        from app.bot.handlers import reseller_settings
        from app.bot.keyboards import SHOP_MENU_ORDER

        callback = MagicMock(data="res:st:menu:add:reseller_apply", answer=AsyncMock())
        with (
            patch.object(reseller_settings, "_gate", AsyncMock(return_value=(SimpleNamespace(user_id=5), None))),
            patch.object(reseller_settings, "get_all_settings", AsyncMock(return_value={"menu_order": "shop,services"})),
            patch.object(reseller_settings, "shop_catalog", AsyncMock(return_value=SHOP_MENU_ORDER)),
            patch("app.services.users.set_settings_bulk", AsyncMock()) as save,
        ):
            await reseller_settings.menu_order_edit(callback, MagicMock(), OWNER)
        save.assert_not_awaited()
        self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))
