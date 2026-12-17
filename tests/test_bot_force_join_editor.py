"""Force-join channels edited as a list from the owner and shop bots.

A channel is added from its @username, id or t.me link, keeps its title and invite link across
bot edits (the old one-line text field dropped them), switches between required and optional
with an explicit target, and each shop changes only its own list.
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers import admin_settings, reseller_settings
from app.bot.handlers import force_join_editor as editor
from app.db.models import Base, BotUser
from app.services import bot_feedback_texts as feedback
from app.services import force_join_edits as edits
from app.services.users import clear_settings_cache, get_setting, parse_force_join_channels, set_setting
from tests.dispatcher_support import create_isolated_dispatcher
from tests.fsm_support import FakeState
from tests.postgres_support import scoped_async_engine

SHOP_A, SHOP_B = 61, 62


def _callbacks(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class CleanTests(unittest.TestCase):
    def test_channel_forms_are_normalised_like_the_web(self) -> None:
        self.assertEqual(edits.clean_channel("@MyChan"), {"id": "@mychan", "required": True})
        self.assertEqual(edits.clean_channel("t.me/c/123456789")["id"], "-100123456789")
        self.assertEqual(edits.clean_channel("۱۲۳۴۵۶۷۸۹۰")["id"], "-1001234567890")
        invite = edits.clean_channel("t.me/+AbCd")
        self.assertEqual(invite["id"], "https://t.me/+AbCd")
        self.assertEqual(invite["link"], "https://t.me/+AbCd")

    def test_hostile_or_unusable_channels_are_refused(self) -> None:
        for raw in ("", "abc", "@a b", "<b>x</b>", "javascript:alert(1)", "https://example.com/x"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                edits.clean_channel(raw)

    def test_links_and_titles(self) -> None:
        self.assertEqual(edits.clean_link("@Chan"), "https://t.me/chan")
        self.assertEqual(edits.clean_link("-"), "")
        with self.assertRaises(ValueError):
            edits.clean_link("https://example.com")
        self.assertEqual(edits.clean_title("  کانال   ما "), "کانال ما")
        self.assertEqual(edits.clean_title("-"), "")
        self.assertEqual(len(edits.clean_title("x" * 200)), edits.TITLE_MAX)


class ListEditTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            session.add_all([
                BotUser(id=SHOP_A, telegram_id=9061, referral_code="fa", role="reseller"),
                BotUser(id=SHOP_B, telegram_id=9062, referral_code="fb", role="reseller"),
            ])
            await session.commit()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def channels(self, shop_id: int | None) -> list[dict]:
        clear_settings_cache()
        async with self.sessions() as session:
            return await edits.list_channels(session, shop_id)

    async def test_title_and_link_survive_other_edits(self) -> None:
        stored = json.dumps([{"id": "@news", "required": True, "title": "خبرها", "link": "https://t.me/+inv"}])
        async with self.sessions() as session:
            await set_setting(session, edits.SETTING_KEY, stored, reseller_id=SHOP_A)
            await session.commit()
            channels, key = await edits.add_channel(session, SHOP_A, "@second")
            await edits.set_required(session, SHOP_A, key, on=False)
            await edits.move_channel(session, SHOP_A, key, up=True)
            await session.commit()
        second, news = await self.channels(SHOP_A)
        self.assertEqual((second["id"], second["required"]), ("@second", False))
        self.assertEqual(news, {"id": "@news", "required": True, "title": "خبرها", "link": "https://t.me/+inv"})
        async with self.sessions() as session:
            raw = await get_setting(session, edits.SETTING_KEY, reseller_id=SHOP_A)
        self.assertEqual(parse_force_join_channels(raw), ["@news"])

    async def test_repeated_switch_keeps_the_target_state(self) -> None:
        async with self.sessions() as session:
            _channels, key = await edits.add_channel(session, SHOP_A, "@one")
            await edits.set_required(session, SHOP_A, key, on=False)
            await edits.set_required(session, SHOP_A, key, on=False)
            await session.commit()
        [channel] = await self.channels(SHOP_A)
        self.assertFalse(channel["required"])

    async def test_title_and_link_edit_and_clear(self) -> None:
        async with self.sessions() as session:
            _channels, key = await edits.add_channel(session, SHOP_A, "@one")
            await edits.set_title(session, SHOP_A, key, "<b>کانال</b>")
            await edits.set_link(session, SHOP_A, key, "https://t.me/+Join")
            await session.commit()
        [channel] = await self.channels(SHOP_A)
        self.assertEqual((channel["title"], channel["link"]), ("<b>کانال</b>", "https://t.me/+Join"))
        async with self.sessions() as session:
            await edits.set_title(session, SHOP_A, key, "-")
            await edits.set_link(session, SHOP_A, key, "-")
            await session.commit()
        [channel] = await self.channels(SHOP_A)
        self.assertEqual(channel, {"id": "@one", "required": True})

    async def test_an_invite_only_channel_keeps_its_link(self) -> None:
        async with self.sessions() as session:
            _channels, key = await edits.add_channel(session, SHOP_A, "t.me/+Private")
            with self.assertRaises(ValueError):
                await edits.set_link(session, SHOP_A, key, "-")

    async def test_duplicates_and_a_full_list_are_refused(self) -> None:
        async with self.sessions() as session:
            await edits.add_channel(session, SHOP_A, "@one")
            with self.assertRaises(ValueError):
                await edits.add_channel(session, SHOP_A, "https://t.me/ONE")
            for number in range(edits.MAX_CHANNELS - 1):
                await edits.add_channel(session, SHOP_A, f"-100{1000000 + number}")
            with self.assertRaises(ValueError):
                await edits.add_channel(session, SHOP_A, "@toomany")
            await session.commit()
        self.assertEqual(len(await self.channels(SHOP_A)), edits.MAX_CHANNELS)

    async def test_another_shop_cannot_touch_a_channel_by_key(self) -> None:
        async with self.sessions() as session:
            _channels, key = await edits.add_channel(session, SHOP_A, "@mine")
            await session.commit()
            for change in (
                edits.delete_channel(session, SHOP_B, key),
                edits.set_required(session, SHOP_B, key, on=False),
                edits.set_title(session, SHOP_B, key, "x"),
            ):
                with self.assertRaises(ValueError):
                    await change
        self.assertEqual(await self.channels(SHOP_B), [])
        self.assertEqual([c["id"] for c in await self.channels(SHOP_A)], ["@mine"])
        self.assertEqual(await self.channels(None), [])

    async def test_delete_removes_only_that_channel(self) -> None:
        async with self.sessions() as session:
            await edits.add_channel(session, SHOP_A, "@one")
            _channels, key = await edits.add_channel(session, SHOP_A, "@two")
            await edits.delete_channel(session, SHOP_A, key)
            await session.commit()
        self.assertEqual([c["id"] for c in await self.channels(SHOP_A)], ["@one"])


class FlowTests(unittest.IsolatedAsyncioTestCase):
    """Whole flows against the database, with Telegram calls replaced."""

    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            session.add(BotUser(id=SHOP_A, telegram_id=9061, referral_code="fa", role="reseller"))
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
        markup = kwargs.get("inline") or kwargs.get("reply_markup")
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

    async def test_add_then_title_from_the_channel_screen(self) -> None:
        await self.tap("fje:r:l")
        self.assertIn("fje:r:n", self.shown[-1][1])
        await self.tap("fje:r:n")
        self.assertEqual(self.state.state, editor.ShopForceJoinInput.value)
        await self.send("@MyChan")
        text, callbacks = self.shown[-1]
        self.assertIn(editor.ADDED, text)
        key = edits.channel_key({"id": "@mychan"})
        self.assertIn(f"fje:r:t:{key}:n", callbacks)
        self.assertIsNone(self.state.state)
        await self.tap(f"fje:r:t:{key}:n")
        await self.send("کانال اصلی")
        clear_settings_cache()
        async with self.sessions() as session:
            [channel] = await edits.list_channels(session, SHOP_A)
        self.assertEqual(channel["title"], "کانال اصلی")

    async def test_a_bad_channel_keeps_the_prompt(self) -> None:
        await self.tap("fje:r:n")
        message = await self.send("not a channel")
        message.answer.assert_awaited_once()
        self.assertEqual(self.state.state, editor.ShopForceJoinInput.value)
        await self.send("انصراف")
        self.assertIsNone(self.state.state)
        self.assertIn("fje:r:n", self.shown[-1][1])

    async def test_stale_or_unknown_callbacks(self) -> None:
        stale = await self.tap("fje:r:X:deadbeef00")
        stale.answer.assert_awaited_once_with()
        self.assertIn("fje:r:n", self.shown[-1][1])
        for data in ("fje:r:zz", "fje:r"):
            callback = await self.tap(data)
            callback.answer.assert_awaited_once_with(feedback.INVALID, show_alert=True)


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_shop_without_settings_permission_is_refused(self) -> None:
        callback = MagicMock(data="fje:r:l", answer=AsyncMock(), message=MagicMock())
        with (
            patch.object(editor, "shop_settings_shop_id", AsyncMock(return_value=None)),
            patch.object(edits, "list_channels", AsyncMock()) as listed,
        ):
            await editor.shop_channels(callback, MagicMock(), SimpleNamespace(id=1), AsyncMock())
        listed.assert_not_awaited()
        callback.answer.assert_awaited_once_with(feedback.NO_SHOP_SETTINGS_ACCESS, show_alert=True)

    async def test_shop_actions_use_the_authenticated_shop(self) -> None:
        key = edits.channel_key({"id": "@mine"})
        callback = MagicMock(data=f"fje:r:X:{key}", answer=AsyncMock(), message=MagicMock())
        with (
            patch.object(editor, "shop_settings_shop_id", AsyncMock(return_value=SHOP_A)),
            patch.object(edits, "list_channels", AsyncMock(return_value=[{"id": "@mine", "required": True}])),
            patch.object(edits, "delete_channel", AsyncMock(return_value=[])) as deleted,
            patch.object(editor, "safe_edit_text", AsyncMock()),
        ):
            await editor.shop_channels(callback, MagicMock(), SimpleNamespace(id=1), AsyncMock())
        self.assertEqual(deleted.await_args.args[1:], (SHOP_A, key))

    def test_views_escape_stored_values_and_fit_callback_limits(self) -> None:
        actor = editor.Actor("r", SHOP_A)
        channel = {"id": "https://t.me/+" + "a" * 60, "required": True, "title": "<b>x</b>", "link": "https://t.me/<i>"}
        for text, markup in (
            editor.item_view(actor, channel, count=2),
            editor.list_view(actor, [channel]),
            editor.confirm_view(actor, channel),
        ):
            self.assertNotIn("<b>x</b>", text)
            for callback_data in _callbacks(markup):
                self.assertLessEqual(len(callback_data.encode()), 64)


class WiringTests(unittest.TestCase):
    def test_owner_editor_is_behind_the_owner_gate(self) -> None:
        create_isolated_dispatcher(self)
        for observer in (editor.owner_router.callback_query, editor.owner_router.message):
            names = {type(m).__name__ for m in observer.middleware}
            self.assertIn("_RequireBotOwnerPrincipal", names)

    def test_the_force_join_settings_open_the_list_instead_of_a_text_field(self) -> None:
        for sections, prefix, audience in ((admin_settings.SECTIONS, "adm", "a"), (reseller_settings.SECTIONS, "res", "r")):
            with self.subTest(prefix=prefix):
                fields = {field[0] for sub in sections["limits"]["subs"] if sub[0] == "force" for field in sub[2]}
                self.assertNotIn("force_join_channel", fields)
                self.assertIn("force_join_enabled", fields)
                rows = editor.channel_list_rows("limits", "force", for_reseller=audience == "r")
                self.assertEqual([b.callback_data for row in rows for b in row], [f"fje:{audience}:l"])
                back = _callbacks(editor.list_view(editor.Actor(audience, None), [])[1])[-1]
                self.assertEqual(back, f"{prefix}:st:sub:limits:force")
        self.assertEqual(editor.channel_list_rows("pay", "force", for_reseller=False), [])


if __name__ == "__main__":
    unittest.main()
