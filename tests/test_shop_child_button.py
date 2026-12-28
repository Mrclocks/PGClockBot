"""«خرید پنل فروش» is a button of the shop's own menu: its owner places, hides, renames and colours it."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from app.api.bot_view import bot_view
from app.api.shop_settings import register_shop_settings
from app.bot import keyboards as kb
from app.bot.handlers import reseller_settings
from app.bot.handlers.menu_editor_tools import visibility_view
from app.bot.handlers.screen_editor import load_screen
from app.bot.menu_nav import build_main_reply_keyboard
from app.bot.reply_keyboards import BTN_CHILD_APPLY, BTN_CHILD_OWN, CHILD_ACTIONS, customer_menu_buttons, reply_action_map
from app.db.models import BotUser, ResellerProfile, ResellerSetting
from app.services.button_styles import allowed_style_setting_keys, grouped_catalog
from app.services.main_menu_items import set_menu_item_shown, shop_catalog
from app.services.screen_editor import EditorActor, can_edit_label
from app.services.shop_bundle import export_shop_bundle, import_shop_bundle
from app.services.shop_menu_order import CHILD_ITEM, SHOW_CHILD_SETTING, shop_menu_order
from app.services.users import (
    clear_settings_cache,
    get_all_settings,
    reset_shop_reseller_id,
    set_settings_bulk,
    set_shop_reseller_id,
)
from tests.child_sales_case import SalesCase
from tests.representative_family import Member
from tests.test_child_applications_bot import BotSalesCase

OLD_ORDER = "shop,services,wallet,support"
LIVE_KEY = "&#34;child_apply&#34;"


class ShopChildButtonCase(BotSalesCase):
    async def save(self, shop: Member, **values: str) -> None:
        async with self.Session() as session:
            await set_settings_bulk(session, values, reseller_id=shop.shop_id)

    async def ui(self, shop: Member) -> dict[str, str]:
        clear_settings_cache()
        async with self.Session() as session:
            return await get_all_settings(session, reseller_id=shop.shop_id)

    async def order(self, shop: Member) -> list[str]:
        return kb._menu_order(await self.ui(shop))

    async def forbid(self, shop: Member) -> None:
        async with self.Session() as session:
            profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == shop.shop_id))
            profile.can_create_children = False
            await session.commit()

    async def menu(self, user_id: int, **kwargs) -> list[str]:
        clear_settings_cache()
        token = set_shop_reseller_id(self.parent.shop_id)
        try:
            async with self.Session() as session:
                markup, _ui, _role = await build_main_reply_keyboard(
                    session, await session.get(BotUser, user_id), is_reseller_bot=True, reseller_owner_id=self.parent.shop_id, **kwargs
                )
        finally:
            reset_shop_reseller_id(token)
        return [button.text for row in markup.keyboard for button in row]


class CustomerMenuTests(ShopChildButtonCase):
    async def test_an_order_saved_before_the_button_existed_shows_it_last(self) -> None:
        await self.save(self.parent, menu_order=OLD_ORDER)
        self.assertEqual((await self.order(self.parent))[-1], CHILD_ITEM)
        menu = await self.menu(self.buyer)
        self.assertIn(BTN_CHILD_APPLY, menu)
        self.assertGreater(menu.index(BTN_CHILD_APPLY), menu.index((await self.ui(self.parent))["btn_support"]))

    async def test_it_stands_where_the_owner_put_it_with_the_owners_text_and_colour(self) -> None:
        await self.save(
            self.parent, menu_order="wallet,child_apply,shop", btn_child_apply="نمایندهٔ ما شوید",
            btn_style_child_apply="success", btn_child_own="پنل من", show_restart_button="0",
        )
        ui = await self.ui(self.parent)
        self.assertEqual(await self.menu(self.buyer), [ui["btn_wallet"], "نمایندهٔ ما شوید", ui["btn_shop"]])
        for action in ("child_apply", "child_own"):
            keyboard = kb.main_reply_keyboard("user", ui=ui, show_reseller_apply=False, child_action=action)
            self.assertEqual(keyboard.keyboard[0][1].style, "success")

    async def test_both_texts_and_the_former_ones_open_its_screen(self) -> None:
        await self.save(self.parent, btn_child_apply="اول", btn_child_own="پنل من")
        await self.save(self.parent, btn_child_apply="دوم")
        actions = reply_action_map("user", ui=await self.ui(self.parent), is_reseller_bot=True)
        for text in ("اول", "دوم", "پنل من", BTN_CHILD_APPLY, BTN_CHILD_OWN):
            self.assertIn(actions[text], CHILD_ACTIONS, text)

    async def test_hiding_it_stops_the_offer_but_not_what_somebody_already_has(self) -> None:
        await self.automatic()
        await self.save(self.parent, menu_order=OLD_ORDER, **{SHOW_CHILD_SETTING: "0"})
        self.assertNotIn(BTN_CHILD_APPLY, await self.menu(self.buyer))
        self.assertNotIn(BTN_CHILD_APPLY, await self.menu(self.parent.shop_id, as_user=True), "nor in the owner's preview")
        app_id = await self.ask(username="ali_shop")
        self.assertIn(BTN_CHILD_APPLY, await self.menu(self.buyer), "an open request is still paid or cancelled there")
        await SalesCase.pay(self, app_id)
        self.assertIn(BTN_CHILD_OWN, await self.menu(self.buyer))
        self.assertNotIn(BTN_CHILD_APPLY, await self.menu(await self.customer(778)))

    async def test_the_platforms_menu_never_has_it(self) -> None:
        async with self.Session() as session:
            platform = await get_all_settings(session, reseller_id=0)
        self.assertNotIn(CHILD_ITEM, kb._menu_order(platform))
        self.assertNotIn(CHILD_ITEM, kb.DEFAULT_MENU_ORDER)
        self.assertNotIn("btn_style_child_apply", allowed_style_setting_keys())
        self.assertNotIn(CHILD_ITEM, {row["id"] for _name, rows in grouped_catalog() for row in rows})
        self.assertIn("btn_style_child_apply", allowed_style_setting_keys(for_reseller=True))


class BotSettingsTests(ShopChildButtonCase):
    async def tap(self, shop: Member, data: str) -> tuple[MagicMock, str, list[str]]:
        clear_settings_cache()
        callback = MagicMock(data=data, answer=AsyncMock())
        with (
            patch.object(reseller_settings, "_gate", AsyncMock(return_value=(MagicMock(user_id=shop.shop_id), None))),
            patch.object(reseller_settings, "safe_edit_text", AsyncMock()) as edited,
        ):
            async with self.Session() as session:
                await reseller_settings.menu_order_edit(callback, session, MagicMock(id=shop.shop_id))
        if not edited.await_args:
            return callback, "", []
        rows = edited.await_args.kwargs["reply_markup"].inline_keyboard
        return callback, edited.await_args.args[1], [button.callback_data for row in rows for button in row]

    async def test_it_is_hidden_shown_and_moved_in_its_own_shop_only(self) -> None:
        await self.save(self.parent, menu_order=OLD_ORDER)
        _callback, text, buttons = await self.tap(self.parent, "res:st:menu:rm:child_apply")
        self.assertNotIn(CHILD_ITEM, await self.order(self.parent))
        self.assertIn("res:st:menu:add:child_apply", buttons)
        self.assertIn("پلن زیرمجموعه", text)
        self.assertIn(CHILD_ITEM, await self.order(self.other))
        await self.tap(self.parent, "res:st:menu:rm:shop")
        self.assertNotIn(CHILD_ITEM, await self.order(self.parent), "another change does not bring it back")
        await self.tap(self.parent, "res:st:menu:add:child_apply")
        order = await self.order(self.parent)
        self.assertEqual(order[-1], CHILD_ITEM)
        await self.tap(self.parent, f"res:st:menu:up:{len(order) - 1}")
        self.assertEqual((await self.order(self.parent))[-2], CHILD_ITEM)

    async def test_a_shop_without_the_right_is_not_offered_it_and_gets_it_with_the_right(self) -> None:
        await self.save(self.other, menu_order=OLD_ORDER)
        await self.forbid(self.other)
        _callback, text, buttons = await self.tap(self.other, "res:st:menu:rm:services")
        self.assertFalse([data for data in buttons if "child_apply" in data])
        self.assertNotIn("پلن زیرمجموعه", text)
        refused, _text, _buttons = await self.tap(self.other, "res:st:menu:add:child_apply")
        self.assertTrue(refused.answer.await_args.kwargs["show_alert"])
        self.assertIn(CHILD_ITEM, await self.order(self.other), "it was never hidden, so it is there once it is allowed")

    async def test_the_menu_editor_lists_it_and_can_change_its_look(self) -> None:
        actor = EditorActor(user_id=self.parent.shop_id, shop_id=self.parent.shop_id)
        async with self.Session() as session:
            screen = await load_screen(session, actor, "c.main")
            button = next(b for b in screen.buttons if b.order_key == CHILD_ITEM)
            self.assertEqual((button.label_key, button.style_id), ("btn_child_apply", CHILD_ITEM))
            self.assertTrue(can_edit_label(actor, button.label_key))
            data = [b.callback_data for row in visibility_view(actor, screen)[1].inline_keyboard for b in row]
            self.assertTrue([d for d in data if d.endswith("child_apply:0")])
            await set_menu_item_shown(
                session, actor, key=CHILD_ITEM, shown=False, current_order=kb._menu_order(screen.ui),
                catalog=screen.menu_catalog, show_flags=kb.sync_show_flags_for_order,
            )
        self.assertNotIn(CHILD_ITEM, await self.order(self.parent))
        await self.forbid(self.other)
        async with self.Session() as session:
            screen = await load_screen(session, EditorActor(user_id=1, shop_id=self.other.shop_id), "c.main")
            self.assertNotIn(CHILD_ITEM, [b.order_key for b in screen.buttons])
            self.assertNotIn(CHILD_ITEM, screen.menu_catalog)
            platform = await load_screen(session, EditorActor(user_id=1, shop_id=None), "c.main")
            self.assertNotIn(CHILD_ITEM, [b.order_key for b in platform.buttons])

    async def test_a_sub_representative_has_no_such_button(self) -> None:
        async with self.Session() as session:
            self.assertIn(CHILD_ITEM, await shop_catalog(session, self.parent.shop_id, kb.SHOP_MENU_ORDER))
            self.assertNotIn(CHILD_ITEM, await shop_catalog(session, self.buyer, kb.SHOP_MENU_ORDER))
        await self.automatic()
        await SalesCase.pay(self, await self.ask(username="ali_shop"))
        async with self.Session() as session:
            self.assertNotIn(CHILD_ITEM, await shop_catalog(session, self.buyer, kb.SHOP_MENU_ORDER))

    async def test_a_copied_shop_keeps_it_hidden(self) -> None:
        await self.save(self.parent, menu_order=OLD_ORDER, **{SHOW_CHILD_SETTING: "0"})
        async with self.Session() as session:
            bundle = await export_shop_bundle(session, reseller_id=self.parent.shop_id)
            await import_shop_bundle(session, bundle, reseller_id=self.other.shop_id)
        self.assertNotIn(CHILD_ITEM, await self.order(self.other))


class WebPageTests(ShopChildButtonCase):
    async def call(self, shop: Member, method: str, path: str, **data: str) -> httpx.Response:
        from app.api.app import render

        clear_settings_cache()
        staff = await self.staff(shop)

        async def get_db():
            async with self.Session() as session:
                yield session

        async def require() -> dict:
            return staff

        app = FastAPI()
        register_shop_settings(app, render=render, require_staff=require, get_db=get_db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.request(method, path, data=data or None)

    async def board(self, shop: Member) -> tuple[str, str, str]:
        response = await self.call(shop, "GET", "/shop-settings?tab=menu")
        self.assertEqual(response.status_code, 200)
        active, pool = response.text.split('id="active-list"', 1)[1].split('id="pool-list"', 1)
        return active, pool, response.text

    async def test_the_board_places_and_hides_it(self) -> None:
        await self.save(self.parent, menu_order=OLD_ORDER)
        active, _pool, page = await self.board(self.parent)
        self.assertIn('data-key="child_apply"', active)
        self.assertIn(LIVE_KEY, page, "the live view has it too")
        await self.call(self.parent, "POST", "/shop-settings/menu-layout", menu_order="child_apply,wallet")
        self.assertEqual(await self.order(self.parent), [CHILD_ITEM, "wallet"])
        await self.call(self.parent, "POST", "/shop-settings/menu-layout", menu_order="wallet")
        self.assertEqual(await self.order(self.parent), ["wallet"])
        active, pool, _page = await self.board(self.parent)
        self.assertNotIn('data-key="child_apply"', active)
        self.assertIn('data-key="child_apply"', pool)
        self.assertIn(CHILD_ITEM, await self.order(self.other))
        await self.call(self.parent, "POST", "/shop-settings?tab=menu", tab="menu", reset_defaults="1")
        self.assertEqual((await self.order(self.parent))[-1], CHILD_ITEM)

    async def test_a_shop_without_the_right_does_not_see_it_and_cannot_send_it(self) -> None:
        await self.forbid(self.other)
        _active, _pool, page = await self.board(self.other)
        self.assertNotIn('data-key="child_apply"', page)
        self.assertNotIn(LIVE_KEY, page)
        await self.call(self.other, "POST", "/shop-settings/menu-layout", menu_order="wallet,child_apply")
        async with self.Session() as session:
            saved = {
                row.key: row.value for row in await session.scalars(
                    select(ResellerSetting).where(ResellerSetting.reseller_user_id == self.other.shop_id)
                )
            }
        self.assertEqual(saved["menu_order"], "wallet")
        self.assertNotIn(SHOW_CHILD_SETTING, saved)

    async def test_the_texts_and_the_colour_are_fields_of_the_shop(self) -> None:
        page = (await self.call(self.parent, "GET", "/shop-settings?tab=buttons")).text
        self.assertIn('name="s_btn_child_apply"', page)
        self.assertIn('name="s_btn_child_own"', page)
        self.assertIn("btn_style_child_apply", (await self.call(self.parent, "GET", "/shop-settings?tab=colors")).text)
        await self.call(self.parent, "POST", "/shop-settings?tab=buttons", tab="buttons", s_btn_child_apply="پنل بخرید")
        self.assertIn("پنل بخرید", await self.menu(self.buyer))


class PureTests(unittest.TestCase):
    def test_the_stored_order_is_read_with_the_button_unless_it_was_hidden(self) -> None:
        for raw, flag, expected in (
            ("shop,wallet", None, ["shop", "wallet", CHILD_ITEM]),
            ("shop,wallet", "0", ["shop", "wallet"]),
            ("child_apply,shop", "1", [CHILD_ITEM, "shop"]),
            ("reseller_apply, miniapp ,shop", "0", ["shop"]),
        ):
            with self.subTest(raw=raw, flag=flag):
                self.assertEqual(shop_menu_order(raw, flag), expected)

    def test_the_live_view_has_it_only_for_a_shop_that_may_sell_it(self) -> None:
        self.assertNotIn(CHILD_ITEM, [key for key, *_ in customer_menu_buttons({}, for_shop=False)])
        for with_child in (True, False):
            keys = [button["key"] for button in bot_view({}, for_shop=True, with_child=with_child)["menu"]["buttons"]]
            self.assertEqual(CHILD_ITEM in keys, with_child)


if __name__ == "__main__":
    unittest.main()
