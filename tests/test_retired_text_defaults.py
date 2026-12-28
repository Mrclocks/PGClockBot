"""Reworded defaults reach installs that never edited them; edited texts and old keyboards keep working."""

from __future__ import annotations

from connection_monitor_support import MonitorDatabaseCase

from app.bot.keyboards import reply_action_map
from app.db.models import ResellerSetting, Setting
from app.services.retired_text_defaults import RETIRED_TEXT_DEFAULTS
from app.services.users import DEFAULT_SETTINGS, clear_settings_cache, get_all_settings

OLD_PRODUCT_LABEL = "📦 محصول و PG"
OLD_MARKETING_CAPTION = "باشگاه مشتریان، پیام گروهی، کد هدیه و کمپین‌ها."


class RetiredDefaultRefreshTests(MonitorDatabaseCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)

    async def test_an_untouched_old_default_shows_the_current_wording(self) -> None:
        async with self.Session() as session:
            session.add_all([
                Setting(key="btn_adm_hub_product", value=OLD_PRODUCT_LABEL),
                Setting(key="screen_caption_a_marketing", value=OLD_MARKETING_CAPTION),
            ])
            await session.commit()
            ui = await get_all_settings(session)
        self.assertEqual(ui["btn_adm_hub_product"], DEFAULT_SETTINGS["btn_adm_hub_product"])
        self.assertEqual(ui["screen_caption_a_marketing"], DEFAULT_SETTINGS["screen_caption_a_marketing"])

    async def test_an_edited_text_stays_as_the_admin_wrote_it(self) -> None:
        async with self.Session() as session:
            session.add(Setting(key="btn_adm_hub_product", value="📦 محصولات من"))
            await session.commit()
            ui = await get_all_settings(session)
        self.assertEqual(ui["btn_adm_hub_product"], "📦 محصولات من")

    async def test_renamed_menu_labels_follow_unless_the_admin_changed_them(self) -> None:
        old = {
            "btn_adm_stg_system": "🖥 سیستم و نمایندگان",
            "btn_adm_st_backup": "💾 بکاپ و نگهداری",
            "btn_adm_st_resellers": "🤝 تنظیمات نمایندگان",
            "btn_res_child_pricing": "👥 زیرمجموعه‌های من",
        }
        async with self.Session() as session:
            session.add_all([Setting(key=key, value=value) for key, value in old.items()])
            session.add(Setting(key="btn_res_st_bot", value="🤖 ربات من"))
            await session.commit()
            ui = await get_all_settings(session)
        for key in old:
            self.assertEqual(ui[key], DEFAULT_SETTINGS[key])
        self.assertEqual(ui["btn_res_st_bot"], "🤖 ربات من")

    async def test_each_shop_follows_only_its_own_stored_value(self) -> None:
        async with self.Session() as session:
            session.add_all([
                ResellerSetting(reseller_user_id=2, key="screen_caption_a_marketing", value=OLD_MARKETING_CAPTION),
                ResellerSetting(reseller_user_id=3, key="screen_caption_a_marketing", value="توضیح فروشگاه سه"),
            ])
            await session.commit()
            shop2 = await get_all_settings(session, reseller_id=2)
            shop3 = await get_all_settings(session, reseller_id=3)
        self.assertEqual(shop2["screen_caption_a_marketing"], DEFAULT_SETTINGS["screen_caption_a_marketing"])
        self.assertEqual(shop3["screen_caption_a_marketing"], "توضیح فروشگاه سه")

    async def test_a_shop_that_kept_the_old_reports_label_sees_the_new_one(self) -> None:
        async with self.Session() as session:
            session.add_all([
                ResellerSetting(reseller_user_id=2, key="btn_res_reports", value="📈 گزارشات"),
                ResellerSetting(reseller_user_id=3, key="btn_res_reports", value="📈 آمار فروش"),
            ])
            await session.commit()
            shop2 = await get_all_settings(session, reseller_id=2)
            shop3 = await get_all_settings(session, reseller_id=3)
        self.assertEqual(shop2["btn_res_reports"], "📈 گزارش مالی")
        self.assertEqual(shop3["btn_res_reports"], "📈 آمار فروش")


class RetiredDefaultTableTests(MonitorDatabaseCase):
    async def test_every_retired_entry_names_a_current_default_with_new_wording(self) -> None:
        for key, previous in RETIRED_TEXT_DEFAULTS.items():
            with self.subTest(key=key):
                self.assertIn(key, DEFAULT_SETTINGS)
                self.assertNotIn(DEFAULT_SETTINGS[key], previous)

    async def test_an_old_label_on_a_stale_keyboard_still_opens_its_menu(self) -> None:
        mapping = reply_action_map("admin", ui=dict(DEFAULT_SETTINGS), include_submenus=True)
        self.assertEqual(mapping.get(OLD_PRODUCT_LABEL), "adm_hub_product")
        self.assertEqual(mapping.get("📈 گزارشات"), "adm_reports")
