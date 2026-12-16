"""Card, link-gateway and crypto-wallet lists edited from the owner and shop bots.

Values are validated like the web form (and stricter for links: https only), a list is capped,
duplicates are refused, and each shop changes only its own list. The method's settings button
opens the list, an entry's fields and button colour can be edited, and switches carry the
target value.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch


from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers import payment_destinations_editor as editor
from app.bot.handlers import admin_settings, reseller_settings
from app.bot.handlers.settings_labels import sub_back
from app.bot.payment_list_entries import sub_entry_callback
from app.db.models import Base, BotUser
from app.services import bot_feedback_texts as feedback
from app.services import payment_destination_edits as edits
from app.services.payment_destinations import MAX_ITEMS, get_payment_cards
from app.services.users import clear_settings_cache, get_setting
from tests.dispatcher_support import create_isolated_dispatcher
from tests.fsm_support import FakeState
from tests.postgres_support import scoped_async_engine

SHOP_A, SHOP_B = 51, 52
CARD = "6037997512345678"


def _callbacks(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class CleanFieldTests(unittest.TestCase):
    def test_valid_values(self) -> None:
        self.assertEqual(edits.clean_field("c", "number", "6037-9975-1234-5678"), CARD)
        self.assertEqual(edits.clean_field("w", "asset", "usdt"), "USDT")
        self.assertEqual(edits.clean_field("w", "network", "trc20"), "TRC20")
        self.assertEqual(
            edits.clean_field("g", "link", "https://pay.example.com/?a={amount}"), "https://pay.example.com/?a={amount}"
        )

    def test_hostile_values_are_refused(self) -> None:
        cases = {
            ("c", "number"): ("1234", "abcd", ""),
            ("g", "name"): ("",),
            ("g", "link"): ("http://pay.example.com", "javascript:{alert(1)}", "tg://x", "https://a b", ""),
            ("w", "asset"): ("U", "<b>"),
            ("w", "network"): ("x", "TRC 20"),
            ("w", "address"): ("short", "has space in it", "<script>alert(1)</script>"),
        }
        for (kind, field), values in cases.items():
            for raw in values:
                with self.subTest(kind=kind, field=field, raw=raw), self.assertRaises(ValueError):
                    edits.clean_field(kind, field, raw)


class ListEditTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            session.add_all([
                BotUser(id=SHOP_A, telegram_id=9051, referral_code="pa", role="reseller"),
                BotUser(id=SHOP_B, telegram_id=9052, referral_code="pb", role="reseller"),
            ])
            await session.commit()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_add_switch_move_delete_on_the_shops_own_list(self) -> None:
        async with self.sessions() as session:
            await edits.add_item(session, "c", SHOP_A, {"number": CARD, "holder": "علی"})
            items = await edits.add_item(session, "c", SHOP_A, {"number": "6219861012345678", "holder": "رضا"})
            self.assertEqual([i["number"] for i in items], [CARD, "6219861012345678"])
            items = await edits.move_item(session, "c", SHOP_A, items[1]["id"], up=True)
            self.assertEqual(items[0]["number"], "6219861012345678")
            for _ in range(2):
                items = await edits.set_item_enabled(session, "c", SHOP_A, items[0]["id"], on=False)
            self.assertFalse(items[0]["enabled"])
            items = await edits.delete_item(session, "c", SHOP_A, items[0]["id"])
            self.assertEqual([i["number"] for i in items], [CARD])
            # The legacy first-entry keys follow the list.
            self.assertEqual(await get_setting(session, "card_number", reseller_id=SHOP_A), CARD)
            self.assertEqual(await get_payment_cards(session, reseller_id=SHOP_B), [])

    async def test_another_shop_cannot_touch_an_item_by_id(self) -> None:
        async with self.sessions() as session:
            items = await edits.add_item(session, "c", SHOP_A, {"number": CARD, "holder": ""})
            with self.assertRaises(ValueError):
                await edits.delete_item(session, "c", SHOP_B, items[0]["id"])
            with self.assertRaises(ValueError):
                await edits.set_item_field(session, "c", SHOP_B, items[0]["id"], "holder", "دزد")
            with self.assertRaises(ValueError):
                await edits.set_item_style(session, "c", SHOP_B, items[0]["id"], "d")
            cards = await get_payment_cards(session, reseller_id=SHOP_A)
        self.assertEqual([(card["holder"], "button_style" in card) for card in cards], [("", False)])

    async def test_an_entrys_fields_and_colour_can_be_edited(self) -> None:
        async with self.sessions() as session:
            items = await edits.add_item(session, "w", SHOP_A, {"asset": "USDT", "network": "TRC20", "address": "TXabc12345"})
            wid = items[0]["id"]
            items = await edits.set_item_field(session, "w", SHOP_A, wid, "network", "bep20")
            items = await edits.set_item_field(session, "w", SHOP_A, wid, "address", "0xabcdef1234")
            items = await edits.set_item_style(session, "w", SHOP_A, wid, "s")
            self.assertEqual((items[0]["network"], items[0]["address"], items[0]["button_style"]), ("BEP20", "0xabcdef1234", "success"))
            self.assertEqual(edits.style_code(items[0]), "s")
            items = await edits.set_item_style(session, "w", SHOP_A, wid, "w")
            self.assertEqual((items[0]["button_style"], edits.style_code(items[0])), ("", "w"))
            items = await edits.set_item_style(session, "w", SHOP_A, wid, "i")
            self.assertNotIn("button_style", items[0])
            with self.assertRaises(ValueError):
                await edits.set_item_field(session, "w", SHOP_A, wid, "address", "bad address")
            with self.assertRaises(ValueError):
                await edits.set_item_field(session, "w", SHOP_A, wid, "number", CARD)
            with self.assertRaises(ValueError):
                await edits.set_item_style(session, "w", SHOP_A, wid, "x")

    async def test_an_edit_that_duplicates_another_entry_is_refused(self) -> None:
        async with self.sessions() as session:
            await edits.add_item(session, "c", SHOP_A, {"number": CARD, "holder": ""})
            items = await edits.add_item(session, "c", SHOP_A, {"number": "6219861012345678", "holder": ""})
            with self.assertRaisesRegex(ValueError, edits.DUPLICATE):
                await edits.set_item_field(session, "c", SHOP_A, items[1]["id"], "number", CARD)

    async def test_duplicates_and_a_full_list_are_refused(self) -> None:
        async with self.sessions() as session:
            await edits.add_item(session, "c", SHOP_A, {"number": CARD, "holder": ""})
            with self.assertRaises(ValueError):
                await edits.add_item(session, "c", SHOP_A, {"number": CARD, "holder": "x"})
            for i in range(1, MAX_ITEMS):
                await edits.add_item(session, "c", SHOP_A, {"number": f"60379975{i:08d}", "holder": ""})
            with self.assertRaises(ValueError) as caught:
                await edits.add_item(session, "c", SHOP_A, {"number": "6219861099999999", "holder": ""})
            self.assertEqual(str(caught.exception), edits.FULL_LIST)


class FlowTests(unittest.IsolatedAsyncioTestCase):
    """Whole flows against the database, with Telegram calls replaced."""

    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            session.add(BotUser(id=SHOP_A, telegram_id=9051, referral_code="pa", role="reseller"))
            await session.commit()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        self.state = FakeState()
        self.actor = editor.Actor("r", SHOP_A)
        self.shown: list[tuple[str, list[str]]] = []
        for name in ("ask_text", "finish_text_step", "safe_edit_text"):
            patcher = patch.object(editor, name, AsyncMock(side_effect=self._record))
            patcher.start()
            self.addCleanup(patcher.stop)
        deleter = patch.object(editor, "delete_user_message", AsyncMock())
        deleter.start()
        self.addCleanup(deleter.stop)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def _record(self, *args, **kwargs) -> None:
        markup = kwargs.get("extra_inline") or kwargs.get("inline") or kwargs.get("reply_markup")
        text = str(kwargs.get("prompt") or kwargs.get("text") or (args[1] if len(args) > 1 else ""))
        self.shown.append((text, _callbacks(markup) if markup else []))
        if "fsm_state" in kwargs:
            await self.state.set_state(kwargs["fsm_state"])

    async def tap(self, data: str) -> MagicMock:
        callback = MagicMock(data=data, answer=AsyncMock(), message=MagicMock())
        async with self.sessions() as session:
            await editor.handle_callback(callback, session, self.state, self.actor)
            await session.commit()
        return callback

    async def send(self, text: str) -> MagicMock:
        message = MagicMock(text=text, answer=AsyncMock())
        async with self.sessions() as session:
            await editor.handle_message(message, session, self.state, self.actor)
            await session.commit()
        return message

    async def wallets(self) -> list[dict]:
        clear_settings_cache()
        async with self.sessions() as session:
            return await edits.list_items(session, "w", SHOP_A)

    async def test_a_wallet_is_added_with_one_tap_coin_and_network(self) -> None:
        await self.tap("pde:r:w:n")
        self.assertIn("pde:r:w:Q:USDT", self.shown[-1][1])
        await self.tap("pde:r:w:Q:TON")
        self.assertIn("pde:r:w:Q:TON", self.shown[-1][1])
        await self.tap("pde:r:w:Q:TON")
        await self.send("UQabc123456789")
        [wallet] = await self.wallets()
        self.assertEqual((wallet["asset"], wallet["network"], wallet["address"]), ("TON", "TON", "UQabc123456789"))

    async def test_a_quick_pick_outside_the_open_step_is_refused(self) -> None:
        callback = await self.tap("pde:r:w:Q:TON")
        callback.answer.assert_awaited_once_with(feedback.INVALID, show_alert=True)
        await self.tap("pde:r:w:n")
        callback = await self.tap("pde:r:w:Q:DOGE")
        callback.answer.assert_awaited_once_with(feedback.INVALID, show_alert=True)
        self.assertEqual(await self.wallets(), [])

    async def test_an_entrys_field_is_edited_from_its_screen(self) -> None:
        async with self.sessions() as session:
            items = await edits.add_item(session, "w", SHOP_A, {"asset": "USDT", "network": "TRC20", "address": "TXabc12345"})
            await session.commit()
        wid = items[0]["id"]
        await self.tap(f"pde:r:w:t:{wid}:address")
        await self.send("TXnew9876543")
        [wallet] = await self.wallets()
        self.assertEqual(wallet["address"], "TXnew9876543")
        self.assertIn(f"pde:r:w:c:{wid}", self.shown[-1][1])

    async def test_the_colour_picker_marks_the_current_colour(self) -> None:
        async with self.sessions() as session:
            items = await edits.add_item(session, "g", SHOP_A, {"name": "<درگاه>", "link": "https://pay.example.com"})
            await session.commit()
        gid = items[0]["id"]
        await self.tap(f"pde:r:g:C:{gid}:d")
        await self.tap(f"pde:r:g:c:{gid}")
        text, callbacks = self.shown[-1]
        self.assertIn(f"pde:r:g:C:{gid}:p", callbacks)
        clear_settings_cache()
        async with self.sessions() as session:
            [gateway] = await edits.list_items(session, "g", SHOP_A)
        self.assertEqual(gateway["button_style"], "danger")


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    def callback(self, data: str) -> MagicMock:
        return MagicMock(data=data, answer=AsyncMock(), message=MagicMock())

    async def test_shop_without_settings_permission_is_refused(self) -> None:
        callback = self.callback("pde:r:c:l")
        with (
            patch.object(editor, "shop_settings_shop_id", AsyncMock(return_value=None)),
            patch.object(edits, "list_items", AsyncMock()) as listed,
        ):
            await editor.shop_destinations(callback, MagicMock(), SimpleNamespace(id=1), AsyncMock())
        listed.assert_not_awaited()
        callback.answer.assert_awaited_once_with(feedback.NO_SHOP_SETTINGS_ACCESS, show_alert=True)

    async def test_shop_actions_use_the_authenticated_shop(self) -> None:
        callback = self.callback("pde:r:c:X:abc123")
        with (
            patch.object(editor, "shop_settings_shop_id", AsyncMock(return_value=SHOP_A)),
            patch.object(edits, "list_items", AsyncMock(return_value=[{"id": "abc123", "number": CARD, "holder": ""}])),
            patch.object(edits, "delete_item", AsyncMock(return_value=[])) as deleted,
            patch.object(editor, "safe_edit_text", AsyncMock()),
        ):
            await editor.shop_destinations(callback, MagicMock(), SimpleNamespace(id=1), AsyncMock())
        self.assertEqual(deleted.await_args.args[1:], ("c", SHOP_A, "abc123"))

    async def test_unknown_kind_or_view_is_refused(self) -> None:
        for data in ("pde:a:z:l", "pde:a:c:zz", "pde:a"):
            callback = self.callback(data)
            with self.subTest(data=data), patch.object(edits, "list_items", AsyncMock(return_value=[])):
                await editor.owner_destinations(callback, MagicMock(), AsyncMock())
                callback.answer.assert_awaited_once_with(feedback.INVALID, show_alert=True)

    async def test_add_flow_asks_each_field_then_saves(self) -> None:
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={editor._STATE_KEY: {"kind": "w", "step": 2, "values": {"asset": "USDT", "network": "TRC20"}}})
        message = MagicMock(text="TXyz1234567890abcdef", answer=AsyncMock())
        with (
            patch.object(edits, "add_item", AsyncMock(return_value=[])) as added,
            patch.object(editor, "finish_text_step", AsyncMock()),
        ):
            await editor.handle_message(message, MagicMock(), state, editor.Actor("r", SHOP_A))
        self.assertEqual(added.await_args.args[1:], ("w", SHOP_A, {"asset": "USDT", "network": "TRC20", "address": "TXyz1234567890abcdef"}))

    async def test_a_bad_value_keeps_the_prompt(self) -> None:
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={editor._STATE_KEY: {"kind": "c", "step": 0, "values": {}}})
        message = MagicMock(text="123", answer=AsyncMock())
        with patch.object(edits, "add_item", AsyncMock()) as added:
            await editor.handle_message(message, MagicMock(), state, editor.Actor("a", None))
        added.assert_not_awaited()
        message.answer.assert_awaited_once()
        state.set_state.assert_not_awaited()

    def test_views_escape_stored_values_and_fit_callback_limits(self) -> None:
        actor = editor.Actor("r", SHOP_A)
        item = {"id": "a" * 12, "name": "<b>x</b>", "link": "https://e.com/<i>", "enabled": True}
        text, markup = editor.item_view(actor, "g", {**item, "id": "a" * 32}, count=2)
        self.assertNotIn("<b>x</b>", text)
        self.assertIn("&lt;b&gt;", text)
        for row in markup.inline_keyboard:
            for button in row:
                self.assertLessEqual(len(button.callback_data.encode()), 64)

    def test_settings_subsections_link_the_lists(self) -> None:
        for kind, sub in editor.SETTINGS_SUB.items():
            for sections in (admin_settings.SECTIONS, reseller_settings.SECTIONS):
                subs = {s[0] for s in sections["pay"]["subs"]}
                self.assertIn(sub, subs, kind)


if __name__ == "__main__":
    unittest.main()


class WiringTests(unittest.TestCase):
    def test_owner_editor_is_behind_the_owner_gate_and_blocked_on_shop_bots(self) -> None:
        dp = create_isolated_dispatcher(self)
        names = {type(m).__name__ for m in editor.owner_router.callback_query.middleware}
        self.assertIn("_RequireBotOwnerPrincipal", names)
        self.assertIn("_BlockPlatformAdminOnResellerBot", names)
        message_names = {type(m).__name__ for m in editor.owner_router.message.middleware}
        self.assertIn("_RequireBotOwnerPrincipal", message_names)
        self.assertIsNotNone(dp)

    def test_the_settings_button_opens_the_list_and_its_settings_return_to_it(self) -> None:
        for kind, sub in editor.SETTINGS_SUB.items():
            for prefix, audience in (("adm", "a"), ("res", "r")):
                with self.subTest(sub=sub, prefix=prefix):
                    self.assertEqual(sub_entry_callback(prefix, "pay", sub), f"pde:{audience}:{kind}:l")
                    self.assertEqual(sub_back(prefix, "pay", sub), f"pde:{audience}:{kind}:l")
                    callbacks = _callbacks(editor.list_view(editor.Actor(audience, None), kind, [])[1])
                    self.assertEqual(callbacks[-2:], [f"{prefix}:st:sub:pay:{sub}", f"{prefix}:st:sec:pay"])
        self.assertEqual(sub_entry_callback("adm", "pay", "methods"), "adm:st:sub:pay:methods")
        self.assertEqual(sub_back("adm", "pay", "methods"), "adm:st:sec:pay")

    def test_the_section_buttons_open_the_lists(self) -> None:
        markup = admin_settings._kb([])
        self.assertIsNotNone(markup)
        for sections, prefix in ((admin_settings.SECTIONS, "adm"), (reseller_settings.SECTIONS, "res")):
            subs = {sub[0] for sub in sections["pay"]["subs"]}
            self.assertLessEqual({"card", "gateway", "crypto", "psp"}, subs)
            fields = {field[0] for sub in sections["pay"]["subs"] if isinstance(sub[2], list) for field in sub[2]}
            # The single-entry keys the lists replaced are no longer offered as fields.
            self.assertFalse(fields & {"card_number", "gateway_link", "crypto_address", "psp_provider", "psp_merchant_id"}, prefix)
