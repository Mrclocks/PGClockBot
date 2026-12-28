"""The panel's live view of the bot: its buttons are the ones the bot sends, and it follows the fields before they are saved."""

from __future__ import annotations

import asyncio
import unittest
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.bot_view import bot_view
from app.bot.reply_keyboards import main_reply_keyboard
from app.db.models import Setting
from app.services.users import DEFAULT_SETTINGS, clear_settings_cache
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness
from tests.test_users_table_browser_e2e import _drive

if TYPE_CHECKING:
    from playwright.sync_api import Page

KEYS = "() => [...document.querySelectorAll('.tg-kb .tg-key-row')].map((row) => [...row.children].map((key) => key.textContent))"


class BotViewTests(unittest.TestCase):
    def texts(self, *, for_shop: bool = False, **changes: str) -> dict[str, str]:
        view = bot_view({**DEFAULT_SETTINGS, **changes}, for_shop=for_shop)
        return {button["key"]: button["text"] for button in view["menu"]["buttons"]}

    def test_the_buttons_are_the_ones_the_bot_sends(self) -> None:
        ui = {**DEFAULT_SETTINGS, "btn_wallet": "پول من", "menu_order": "wallet,shop,services", "show_restart_button": "0"}
        sent = [key.text for row in main_reply_keyboard("user", has_services=True, ui=ui, show_reseller_apply=False).keyboard for key in row]
        texts = self.texts(btn_wallet="پول من")
        self.assertEqual(sent, [texts[key] for key in ("wallet", "shop", "services")])

    def test_a_feature_that_is_off_has_no_button(self) -> None:
        self.assertIn("loyalty", self.texts(loyalty_enabled="1"))
        self.assertNotIn("loyalty", self.texts(loyalty_enabled="0"))

    def test_a_shop_is_not_shown_what_its_bot_never_offers(self) -> None:
        self.assertIn("reseller_apply", self.texts())
        self.assertNotIn("reseller_apply", self.texts(for_shop=True))

    def test_the_saved_order_is_read_as_the_bot_reads_it(self) -> None:
        for saved in ("", "wallet,referral,support", "shop,gone,wallet"):
            with self.subTest(saved=saved):
                ui = {**DEFAULT_SETTINGS, "menu_order": saved, "loyalty_enabled": "1", "show_restart_button": "0"}
                sent = [key.text for row in main_reply_keyboard("user", has_services=True, ui=ui, show_trial=True).keyboard for key in row]
                view = bot_view(ui, for_shop=False)["menu"]
                texts = {button["key"]: button["text"] for button in view["buttons"]}
                self.assertEqual([texts[key] for key in view["order"].split(",") if key in texts], sent)

    def test_broken_saved_rows_are_ignored(self) -> None:
        self.assertIsNone(bot_view({**DEFAULT_SETTINGS, "menu_rows_c_main": "{broken"}, for_shop=False)["menu"]["rows"])


class BotViewPageTests(RoutesHarness):
    async def page(self, tab: str, **settings: str) -> str:
        async with async_sessionmaker(self.engine)() as session:
            session.add_all([Setting(key=key, value=value) for key, value in settings.items()])
            await session.commit()
        clear_settings_cache()
        response = await self.call(OWNER_SESSION, "GET", f"/settings?tab={tab}")
        self.assertEqual(response.status_code, 200)
        return response.text

    async def test_the_menu_follows_the_order_and_the_layout_before_saving(self) -> None:
        def steps(page: Page) -> dict:
            # The save is still on its way: what is seen comes from the page itself.
            page.route("**/*", lambda route: None if route.request.method == "POST" else route.continue_())
            got = {"first": page.evaluate(KEYS)}
            page.locator('.dnd-item[data-key="wallet"] .btn-up').click()
            got["moved"] = page.evaluate(KEYS)
            page.evaluate("""() => { const field = document.querySelector('[name="menu_layout"]');
              field.value = 'classic'; field.dispatchEvent(new Event('change', { bubbles: true })); }""")
            got["single"] = page.evaluate(KEYS)
            page.locator('.ui-switch:has([name="show_restart_button"])').click()
            return {**got, "restart": page.evaluate(KEYS)}

        html = await self.page("menu", menu_order="shop,wallet,support", btn_shop="خرید", btn_wallet="کیف", btn_support="کمک", btn_restart="از نو", show_restart_button="0")
        got = await asyncio.to_thread(_drive, html, steps)
        self.assertEqual(got["first"], [["خرید", "کیف"], ["کمک"]])
        self.assertEqual(got["moved"], [["کیف", "خرید"], ["کمک"]])
        self.assertEqual(got["single"], [["کیف"], ["خرید"], ["کمک"]])
        self.assertEqual(got["restart"], [["کیف"], ["خرید"], ["کمک"], ["از نو"]])

    async def test_the_welcome_message_is_shown_as_it_is_typed_and_stays_text(self) -> None:
        def steps(page: Page) -> list[str]:
            words = page.locator("[data-bot-view-text]")
            first = words.inner_text()
            for name, value in (("s_shop_title", "فروشگاه نو"), ("s_welcome_text", "<b>{user_name}</b> &lt;i&gt; در {shop_title}")):
                page.evaluate("""([name, value]) => { const field = document.querySelector(`[name="${name}"]`);
                  field.value = value; field.dispatchEvent(new Event('input', { bubbles: true })); }""", [name, value])
            return [first, words.inner_text()]

        html = await self.page("messages", shop_title="کلاک", welcome_text="سلام {name}، به {shop_title} خوش آمدید")
        self.assertEqual(await asyncio.to_thread(_drive, html, steps), ["سلام علی، به کلاک خوش آمدید", "علی <i> در فروشگاه نو"])


if __name__ == "__main__":
    unittest.main()
