"""«👁 نمایش و پنهان دکمه‌ها» and «↺ پیش‌فرض این منو» in the menu editor."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot import keyboards as kb
from app.bot.handlers import menu_editor_tools as tools
from app.bot.screen_registry import ScreenContext, screen_buttons
from app.db.models import ResellerSetting, Setting
from app.services.button_styles import CATALOG_BY_ID, normalize_style
from app.services.main_menu_items import menu_items, order_with_item
from app.services.menu_reset import MenuLook, menu_reset_values
from app.services.screen_editor import EditorActor, edit_mode_store, set_editor_enabled
from app.services.users import DEFAULT_SETTINGS, clear_settings_cache, get_all_settings, set_setting
from tests.postgres_support import add_shop_users, scoped_async_engine
from tests.test_bot_ui_keyboard_snapshots import sample_reseller_profile

OWNER = EditorActor(user_id=7, shop_id=None)
SHOP_A = 501
SHOP_B = 502
SHOP_OWNER = EditorActor(user_id=8, shop_id=SHOP_A)
CATALOG = kb.DEFAULT_MENU_ORDER


class MainMenuOrderTests(unittest.TestCase):
    def test_a_shown_button_returns_to_its_catalog_place_among_the_shown_ones(self) -> None:
        order = order_with_item(["shop", "wallet", "support"], CATALOG, key="services", shown=True, for_shop=False)
        self.assertEqual(order, ["shop", "services", "wallet", "support"])

    def test_a_shown_button_keeps_the_owners_order_of_the_others(self) -> None:
        order = order_with_item(["shop", "support", "wallet"], CATALOG, key="loyalty", shown=True, for_shop=False)
        self.assertEqual(order, ["shop", "support", "wallet", "loyalty"])

    def test_showing_twice_or_hiding_twice_saves_the_same_order(self) -> None:
        once = order_with_item(["shop", "wallet"], CATALOG, key="support", shown=True, for_shop=False)
        self.assertEqual(order_with_item(once, CATALOG, key="support", shown=True, for_shop=False), once)
        hidden = order_with_item(once, CATALOG, key="support", shown=False, for_shop=False)
        self.assertEqual(order_with_item(hidden, CATALOG, key="support", shown=False, for_shop=False), hidden)

    def test_shop_is_hidden_and_shown_like_the_others(self) -> None:
        hidden = order_with_item(["shop", "wallet"], CATALOG, key="shop", shown=False, for_shop=False)
        self.assertEqual(hidden, ["wallet"])
        self.assertEqual(order_with_item(hidden, CATALOG, key="shop", shown=True, for_shop=False), ["shop", "wallet"])

    def test_the_last_button_every_customer_sees_cannot_be_hidden(self) -> None:
        for key in ("shop", "wallet", "support"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                order_with_item([key, "services", "loyalty"], CATALOG, key=key, shown=False, for_shop=False)

    def test_a_shop_never_offers_the_reseller_request(self) -> None:
        with self.assertRaises(ValueError):
            order_with_item(["shop"], CATALOG, key="reseller_apply", shown=True, for_shop=True)
        self.assertNotIn("reseller_apply", [item.key for item in menu_items(["shop"], CATALOG, for_shop=True)])

    def test_unknown_keys_are_refused(self) -> None:
        with self.assertRaises(ValueError):
            order_with_item(["shop"], CATALOG, key="guide", shown=True, for_shop=False)


class MenuResetValuesTests(unittest.TestCase):
    def _look(self, screen_id: str, *, style_ids: tuple[str, ...] = ()) -> MenuLook:
        buttons = screen_buttons(screen_id, ScreenContext(ui=dict(DEFAULT_SETTINGS), profile=sample_reseller_profile()))
        return MenuLook(
            screen_id=screen_id,
            audience="customer" if screen_id.startswith("c.") else "admin",
            label_keys=tuple(b.label_key for b in buttons if b.label_key),
            style_ids=style_ids,
            has_rows=True,
        )

    def test_reset_puts_back_shipped_texts_colors_and_rows(self) -> None:
        values = menu_reset_values(OWNER, self._look("c.wallet", style_ids=("wallet_topup",)))
        self.assertEqual(values["btn_wallet_topup"], DEFAULT_SETTINGS["btn_wallet_topup"])
        self.assertEqual(values["btn_style_wallet_topup"], normalize_style(CATALOG_BY_ID["wallet_topup"]["default"]))
        self.assertEqual(values["menu_rows_c_wallet"], "")
        self.assertNotIn("menu_order", values)

    def test_a_shop_reset_skips_colors_the_shop_may_not_change(self) -> None:
        values = menu_reset_values(SHOP_OWNER, self._look("c.wallet", style_ids=("wallet_topup", "adm_dash")))
        self.assertIn("btn_style_wallet_topup", values)
        self.assertNotIn("btn_style_adm_dash", values)

    def test_a_shop_cannot_reset_an_admin_menu(self) -> None:
        with self.assertRaises(ValueError):
            menu_reset_values(SHOP_OWNER, self._look("a.home"))


def _callback(data: str) -> MagicMock:
    callback = MagicMock()
    callback.data = data
    callback.answer = AsyncMock()
    callback.message = MagicMock()
    callback.message.edit_text = AsyncMock()
    return callback


class MenuToolFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from app.db import Base
        import app.db.models  # noqa: F401  (registers every table on Base)

        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        await add_shop_users(self.Session, SHOP_A, SHOP_B)
        clear_settings_cache()
        async with self.Session() as session:
            await set_editor_enabled(session, True)
        edit_mode_store.activate(OWNER)
        edit_mode_store.activate(SHOP_OWNER)

    async def asyncTearDown(self) -> None:
        edit_mode_store.deactivate(OWNER)
        edit_mode_store.deactivate(SHOP_OWNER)
        clear_settings_cache()
        await self.engine.dispose()

    async def _owner(self, data: str) -> MagicMock:
        callback = _callback(data)
        async with self.Session() as session:
            await tools.owner_tools(callback, session, MagicMock(id=OWNER.user_id))
        clear_settings_cache()
        return callback

    async def _shop(self, data: str) -> MagicMock:
        callback = _callback(data)
        with patch("app.bot.handlers.screen_editor.shop_settings_shop_id", AsyncMock(return_value=SHOP_A)):
            async with self.Session() as session:
                await tools.shop_tools(
                    callback, session, MagicMock(id=SHOP_OWNER.user_id), is_reseller_bot=True, reseller_owner_id=SHOP_A
                )
        clear_settings_cache()
        return callback

    async def _platform(self, key: str) -> str | None:
        async with self.Session() as session:
            return await session.scalar(select(Setting.value).where(Setting.key == key))

    async def _shop_value(self, shop_id: int, key: str) -> str | None:
        async with self.Session() as session:
            return await session.scalar(
                select(ResellerSetting.value).where(ResellerSetting.reseller_user_id == shop_id, ResellerSetting.key == key)
            )

    @staticmethod
    def _alerted(callback: MagicMock) -> bool:
        return bool(callback.answer.await_args and callback.answer.await_args.kwargs.get("show_alert"))

    async def test_owner_hides_and_shows_a_main_menu_button(self) -> None:
        listing = await self._owner("edx:a:v:c.main")
        self.assertFalse(self._alerted(listing))
        await self._owner("edx:a:s:c.main:wallet:0")
        self.assertNotIn("wallet", (await self._platform("menu_order")).split(","))
        self.assertEqual(await self._platform("show_wallet"), "0")
        await self._owner("edx:a:s:c.main:wallet:1")
        await self._owner("edx:a:s:c.main:wallet:1")
        order = (await self._platform("menu_order")).split(",")
        self.assertEqual(order.count("wallet"), 1)
        self.assertEqual(await self._platform("show_wallet"), "1")

    async def test_a_hidden_shop_button_stays_hidden_in_the_bot_until_it_is_shown_again(self) -> None:
        await self._owner("edx:a:s:c.main:shop:0")
        self.assertEqual(await self._platform("show_shop"), "0")
        self.assertNotIn("خرید", await self._home_labels(None))
        # Moving on in the same settings from another place keeps the choice.
        await self._owner("edx:a:s:c.main:loyalty:0")
        self.assertNotIn("خرید", await self._home_labels(None))
        self.assertIn("خرید", await self._home_labels(SHOP_A))
        await self._owner("edx:a:s:c.main:shop:1")
        self.assertIn("خرید", await self._home_labels(None))

    async def test_a_shop_hides_shop_only_in_its_own_bot(self) -> None:
        await self._shop("edx:r:s:c.main:shop:0")
        self.assertNotIn("خرید", await self._home_labels(SHOP_A))
        self.assertIn("خرید", await self._home_labels(SHOP_B))
        self.assertIn("خرید", await self._home_labels(None))

    async def _home_labels(self, shop_id: int | None) -> str:
        clear_settings_cache()
        async with self.Session() as session:
            ui = await get_all_settings(session, reseller_id=shop_id or 0)
        return " ".join(b.text for row in kb.main_reply_keyboard("user", ui=ui).keyboard for b in row)

    async def test_shop_owner_changes_only_their_own_main_menu(self) -> None:
        await self._shop("edx:r:s:c.main:wallet:0")
        self.assertNotIn("wallet", (await self._shop_value(SHOP_A, "menu_order")).split(","))
        self.assertIsNone(await self._shop_value(SHOP_B, "menu_order"))
        self.assertIsNone(await self._platform("menu_order"))

    async def test_shop_owner_cannot_add_the_reseller_request_or_open_admin_menus(self) -> None:
        self.assertTrue(self._alerted(await self._shop("edx:r:s:c.main:reseller_apply:1")))
        self.assertIsNone(await self._shop_value(SHOP_A, "menu_order"))
        self.assertTrue(self._alerted(await self._shop("edx:r:z:a.home")))

    async def test_owner_resets_a_menu_after_confirming(self) -> None:
        async with self.Session() as session:
            await set_setting(session, "btn_wallet_topup", "💳 شارژ", reseller_id=0)
            await set_setting(session, "btn_style_wallet_topup", "danger", reseller_id=0)
        clear_settings_cache()
        ask = await self._owner("edx:a:z:c.wallet")
        self.assertEqual(await self._platform("btn_wallet_topup"), "💳 شارژ")
        markup = ask.message.edit_text.await_args.kwargs["reply_markup"]
        self.assertEqual(markup.inline_keyboard[0][0].callback_data, "edx:a:x:c.wallet")
        await self._owner("edx:a:x:c.wallet")
        self.assertEqual(await self._platform("btn_wallet_topup"), DEFAULT_SETTINGS["btn_wallet_topup"])
        default_color = normalize_style(CATALOG_BY_ID["wallet_topup"]["default"])
        self.assertEqual(await self._platform("btn_style_wallet_topup"), default_color)

    async def test_shop_reset_stays_inside_the_shop(self) -> None:
        async with self.Session() as session:
            await set_setting(session, "btn_wallet_topup", "شارژ ب", reseller_id=SHOP_B)
        await self._shop("edx:r:x:c.wallet")
        self.assertEqual(await self._shop_value(SHOP_A, "btn_wallet_topup"), DEFAULT_SETTINGS["btn_wallet_topup"])
        self.assertEqual(await self._shop_value(SHOP_B, "btn_wallet_topup"), "شارژ ب")
        self.assertIsNone(await self._platform("btn_wallet_topup"))

    async def test_tools_refuse_after_edit_mode_expired(self) -> None:
        edit_mode_store.deactivate(OWNER)
        for data in ("edx:a:s:c.main:wallet:0", "edx:a:x:c.wallet"):
            with self.subTest(data=data):
                self.assertTrue(self._alerted(await self._owner(data)))
        self.assertIsNone(await self._platform("menu_order"))
        self.assertIsNone(await self._platform("btn_wallet_topup"))

    def test_malformed_callbacks_are_rejected(self) -> None:
        for data in (
            "edx:a:v:c.wallet", "edx:a:s:c.wallet:wallet:1", "edx:a:s:c.main:wallet:2", "edx:x:z:c.main",
            "edx:a:z:no.such", "edx:a:q:c.main", "", None,
        ):
            with self.subTest(data=data):
                self.assertIsNone(tools.parse_request(data))


class PanelEntryTests(unittest.TestCase):
    def test_only_main_menus_offer_show_and_hide(self) -> None:
        from app.bot.handlers import screen_editor as editor

        main = [b.callback_data for b in editor._tools_row(OWNER, "c.main")]
        wallet = [b.callback_data for b in editor._tools_row(OWNER, "c.wallet")]
        self.assertEqual(main, ["edx:a:v:c.main", "edx:a:z:c.main"])
        self.assertEqual(wallet, ["edx:a:z:c.wallet"])
