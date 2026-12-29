"""Web panel: reset to defaults of a whole settings page and of one text, and the message field order."""

from __future__ import annotations

import unittest

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.keyboards import default_menu_layout_settings
from app.db.models import ResellerSetting, Setting
from app.services.daily_report import DEFAULT_REPORT_TEMPLATE
from app.services.setting_defaults import RESET_QUESTIONS, text_default
from app.services.users import DEFAULT_SETTINGS, SETTING_GROUPS, clear_settings_cache
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness


class ResetTabsTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)

    async def request(self, session_payload: dict, method: str, path: str, data: dict | None = None):
        cookie = f"session={self.signer.dumps(session_payload)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}
        return await self.client.request(method, path, headers=headers, data=data)

    async def stored(self, key: str, *, shop: int | None = None) -> str | None:
        clear_settings_cache()
        async with self.Session() as session:
            if shop is None:
                return await session.scalar(select(Setting.value).where(Setting.key == key))
            return await session.scalar(
                select(ResellerSetting.value).where(ResellerSetting.reseller_user_id == shop, ResellerSetting.key == key)
            )

    async def test_every_page_with_a_question_offers_the_reset_to_the_owner_and_to_a_shop(self) -> None:
        for session, base in ((OWNER_SESSION, "/settings"), (SHOP_SESSION, "/shop-settings")):
            for tab, question in RESET_QUESTIONS.items():
                with self.subTest(base=base, tab=tab):
                    page = await self.request(session, "GET", f"{base}?tab={tab}")
                    self.assertIn(question, page.text)
                    self.assertIn(f'action="{base}?tab={tab}"', page.text)
        # One text and the shop's own name: the text has its own way back.
        page = await self.request(OWNER_SESSION, "GET", "/settings?tab=welcome")
        self.assertNotIn('name="reset_defaults"', page.text)
        self.assertIn("data-shipped", page.text)

    async def test_the_texts_of_the_buttons_go_back_and_the_top_up_amounts_and_colours_stay(self) -> None:
        async with self.Session() as session:
            session.add_all([Setting(key="wallet_topup_presets", value="70000"), Setting(key="btn_style_shop", value="danger"),
                             Setting(key="btn_shop", value="بخر")])
            await session.commit()
        reset = await self.request(OWNER_SESSION, "POST", "/settings?tab=buttons", {"reset_defaults": "1"})
        self.assertIn("saved=1", reset.headers["location"])
        self.assertEqual(await self.stored("btn_shop"), DEFAULT_SETTINGS["btn_shop"])
        self.assertEqual(await self.stored("wallet_topup_presets"), "70000")
        self.assertEqual(await self.stored("btn_style_shop"), "danger")

    async def test_a_shop_reset_changes_its_own_texts_only(self) -> None:
        async with self.Session() as session:
            session.add_all([Setting(key="screen_title_c_wallet", value="کیف مالک"),
                             ResellerSetting(reseller_user_id=5, key="screen_title_c_wallet", value="کیف فروشگاه")])
            await session.commit()
        await self.request(SHOP_SESSION, "POST", "/shop-settings?tab=screens", {"reset_defaults": "1"})
        self.assertEqual(await self.stored("screen_title_c_wallet", shop=5), DEFAULT_SETTINGS["screen_title_c_wallet"])
        self.assertEqual(await self.stored("screen_title_c_wallet"), "کیف مالک")

    async def test_a_page_with_keys_and_cards_is_never_reset_as_a_whole(self) -> None:
        async with self.Session() as session:
            session.add(Setting(key="force_join_msg", value="متن من"))
            await session.commit()
        await self.request(OWNER_SESSION, "POST", "/settings?tab=limits", {"reset_defaults": "1"})
        self.assertEqual(await self.stored("force_join_msg"), "متن من")

    async def test_messages_reset_brings_back_the_texts(self) -> None:
        await self.request(OWNER_SESSION, "POST", "/settings?tab=messages", {"s_shop_empty_text": "خالی"})
        await self.request(OWNER_SESSION, "POST", "/settings?tab=messages", {"reset_defaults": "1"})
        self.assertEqual(await self.stored("shop_empty_text"), DEFAULT_SETTINGS["shop_empty_text"])

    async def test_menu_reset_restores_the_order_and_layout(self) -> None:
        await self.request(OWNER_SESSION, "POST", "/settings?tab=menu", {"menu_order": "wallet,shop", "menu_layout": "classic"})
        self.assertEqual(await self.stored("menu_order"), "wallet,shop")
        await self.request(OWNER_SESSION, "POST", "/settings?tab=menu", {"reset_defaults": "1"})
        self.assertEqual(await self.stored("menu_order"), DEFAULT_SETTINGS["menu_order"])
        self.assertEqual(await self.stored("menu_layout"), DEFAULT_SETTINGS["menu_layout"])

    async def test_a_shop_menu_reset_never_offers_the_reseller_application(self) -> None:
        await self.request(SHOP_SESSION, "POST", "/shop-settings?tab=menu", {"reset_defaults": "1"})
        order = await self.stored("menu_order", shop=5)
        self.assertNotIn("reseller_apply", order.split(","))
        self.assertEqual(await self.stored("show_reseller_apply", shop=5), "0")
        self.assertNotEqual(await self.stored("menu_order"), order)


class TextDefaultTests(unittest.TestCase):
    def test_wording_has_a_way_back(self) -> None:
        for key in ("card_pay_text", "btn_pay_card", "force_join_msg", "entry_approval_phone_text", "referral_text"):
            self.assertEqual(text_default(key), DEFAULT_SETTINGS[key], key)
        self.assertEqual(text_default("admin_daily_report_template"), DEFAULT_REPORT_TEMPLATE)

    def test_an_empty_notice_means_the_shipped_text(self) -> None:
        self.assertEqual(text_default("notice_text_service_extend"), "")

    def test_what_belongs_to_the_shop_has_none(self) -> None:
        for key in ("shop_title", "cardpay_base_url", "cardpay_api_key", "payment_cards", "pg_username_prefix", "terms_entry_text",
                    "referral_bonus", "pay_card_enabled", "no_such_key"):
            self.assertIsNone(text_default(key), key)


class MenuDefaultsTests(unittest.TestCase):
    def test_platform_and_shop_menu_defaults(self) -> None:
        self.assertIn("reseller_apply", default_menu_layout_settings(for_shop=False)["menu_order"])
        shop = default_menu_layout_settings(for_shop=True)
        self.assertNotIn("reseller_apply", shop["menu_order"])
        self.assertEqual(shop["show_reseller_apply"], "0")

    def test_connection_status_texts_come_last(self) -> None:
        keys = [field[0] for field in SETTING_GROUPS["متن پیام‌ها"]]
        first_status = next(i for i, key in enumerate(keys) if key.startswith("connection_status_"))
        self.assertTrue(all(key.startswith("connection_status_") for key in keys[first_status:]))


if __name__ == "__main__":
    unittest.main()
