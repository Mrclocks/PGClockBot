"""«ربات اعلان»: a checked, sealed token; notices routed per kind; nothing lost when it cannot deliver."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramForbiddenError, TelegramUnauthorizedError
from aiogram.methods import GetMe
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select

from app.api.notify_bot_pages import flash_for_test
from app.db.models import ResellerProfile, Setting
from app.services import notifications, notify_bot
from app.services.notify_bot_handoff import open_handoff
from app.services.secret_box import hash_bot_token
from app.services.users import clear_settings_cache, set_settings_bulk
from tests.postgres_support import PostgresTestCase, add_shop_users
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

MAIN_TOKEN = "111111:" + "M" * 35
NOTIFY_TOKEN = "222222:" + "N" * 35
SHOP_TOKEN = "333333:" + "S" * 35
ADMINS = [7001, 7002]


def _opener(*, username: str = "pg_alerts_bot", error: Exception | None = None):
    bot = MagicMock(session=MagicMock(close=AsyncMock()))
    bot.get_me = AsyncMock(side_effect=error) if error else AsyncMock(return_value=SimpleNamespace(username=username))
    return lambda _token: bot


class StoredTokenCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)

    async def connect(self, token: str, **opener_kwargs) -> str:
        async with self.Session() as session:
            return await notify_bot.connect(session, token, main_token=MAIN_TOKEN, opener=_opener(**opener_kwargs))

    async def stored(self, key: str) -> str | None:
        async with self.Session() as session:
            return await session.scalar(select(Setting.value).where(Setting.key == key))


class ConnectTests(StoredTokenCase):
    async def test_a_checked_token_is_stored_sealed_with_its_username(self) -> None:
        self.assertEqual(await self.connect(NOTIFY_TOKEN), "pg_alerts_bot")
        sealed = await self.stored(notify_bot.TOKEN_KEY)
        self.assertNotIn(NOTIFY_TOKEN, sealed or "")
        self.assertEqual(await self.stored(notify_bot.USERNAME_KEY), "pg_alerts_bot")
        async with self.Session() as session:
            state = await notify_bot.load_state(session)
        self.assertTrue(state.connected)

    async def test_a_malformed_token_is_refused_before_telegram_is_asked(self) -> None:
        opener = _opener()
        async with self.Session() as session:
            with self.assertRaises(notify_bot.NotifyBotRefused):
                await notify_bot.connect(session, "<script>", main_token=MAIN_TOKEN, opener=opener)
        opener("x").get_me.assert_not_awaited()

    async def test_the_main_bot_or_a_shop_bot_cannot_be_reused(self) -> None:
        await add_shop_users(self.Session, 5)
        async with self.Session() as session:
            session.add(ResellerProfile(user_id=5, is_active=False, bot_token_hash=hash_bot_token(SHOP_TOKEN)))
            await session.commit()
        for token in (MAIN_TOKEN, SHOP_TOKEN):
            with self.assertRaises(notify_bot.NotifyBotRefused) as caught:
                await self.connect(token)
            self.assertEqual(str(caught.exception), notify_bot.TOKEN_IN_USE)
        self.assertIsNone(await self.stored(notify_bot.TOKEN_KEY))

    async def test_a_token_telegram_rejects_is_not_stored(self) -> None:
        error = TelegramUnauthorizedError(method=GetMe(), message="Unauthorized")
        with self.assertRaises(notify_bot.NotifyBotRefused) as caught:
            await self.connect(NOTIFY_TOKEN, error=error)
        self.assertEqual(str(caught.exception), notify_bot.TOKEN_REJECTED)
        self.assertIsNone(await self.stored(notify_bot.TOKEN_KEY))

    async def test_disconnecting_keeps_the_choices_for_later(self) -> None:
        await self.connect(NOTIFY_TOKEN)
        async with self.Session() as session:
            await notify_bot.save_routes(session, {notify_bot.route_key("notify_new_member"): "1"})
            await notify_bot.disconnect(session)
        clear_settings_cache()
        async with self.Session() as session:
            state = await notify_bot.load_state(session)
        self.assertFalse(state.connected)
        self.assertTrue(state.routes["notify_new_member"])


class RoutingTests(StoredTokenCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.main_bot = MagicMock(name="main")
        self.main_bot.me = AsyncMock(return_value=SimpleNamespace(username="pg_main_bot"))
        self.notify_bot = MagicMock(name="notify", session=MagicMock(close=AsyncMock()))
        patcher = patch.object(notify_bot, "open_bot", return_value=self.notify_bot)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def route(self, key: str, *, connected: bool = True) -> None:
        values = {notify_bot.route_key(key): "1"}
        if connected:
            values[notify_bot.TOKEN_KEY] = notify_bot.seal_bot_token(NOTIFY_TOKEN) or ""
        async with self.Session() as session:
            await set_settings_bulk(session, values, reseller_id=0)
        clear_settings_cache()

    async def deliver(self, key: str, send) -> int:
        async with self.Session() as session:
            return await notify_bot.deliver_platform_notice(session, key, self.main_bot, list(ADMINS), send)

    async def test_an_unrouted_notice_comes_from_the_main_bot(self) -> None:
        send = AsyncMock(return_value=2)
        self.assertEqual(await self.deliver("notify_new_member", send), 2)
        send.assert_awaited_once_with(self.main_bot, ADMINS, False)

    async def test_a_routed_notice_comes_from_the_notification_bot_with_links_only(self) -> None:
        await self.route("notify_new_member")
        send = AsyncMock(return_value=1)
        self.assertEqual(await self.deliver("notify_new_member", send), 2)
        self.assertEqual([c.args for c in send.await_args_list],
                         [(self.notify_bot, [7001], True), (self.notify_bot, [7002], True)])
        self.notify_bot.session.close.assert_awaited()

    async def test_an_admin_who_never_started_it_still_gets_the_notice_from_the_main_bot(self) -> None:
        await self.route("notify_new_member")

        async def send(bot, chats, link_only):
            return 0 if bot is self.notify_bot and chats == [7002] else 1

        self.assertEqual(await self.deliver("notify_new_member", send), 2)

    async def test_action_notices_never_leave_the_main_bot(self) -> None:
        for key in ("notify_pending_approval", "notify_new_ticket", "notify_entry_approval"):
            await self.route(key)
            send = AsyncMock(return_value=2)
            await self.deliver(key, send)
            send.assert_awaited_once_with(self.main_bot, ADMINS, False)

    async def test_a_route_without_a_connected_bot_falls_back_to_the_main_bot(self) -> None:
        await self.route("notify_new_member", connected=False)
        send = AsyncMock(return_value=2)
        await self.deliver("notify_new_member", send)
        send.assert_awaited_once_with(self.main_bot, ADMINS, False)

    async def test_the_dispatcher_sends_a_routed_notice_with_its_links_and_a_way_back_to_its_buttons(self) -> None:
        await self.route("notify_new_member")
        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="کاربر", callback_data="adm:users:view:1"),
            InlineKeyboardButton(text="پنل", url="https://panel.example.com/users"),
        ]])
        sent = AsyncMock(return_value=1)
        with patch.object(notifications, "_send_to_chats", sent), \
                patch.object(notifications, "get_settings", return_value=SimpleNamespace(admin_ids=[7001])), \
                patch.object(notifications, "notify_enabled", AsyncMock(return_value=True)):
            async with self.Session() as session:
                await notifications._dispatch_dual_notify(
                    self.main_bot, session, "notify_new_member", "text", markup=markup, platform=True, shop=False,
                )
        bot, _chats, _text = sent.await_args.args
        self.assertIs(bot, self.notify_bot)
        buttons = [b for row in sent.await_args.kwargs["markup"].inline_keyboard for b in row]
        self.assertTrue(all(b.url for b in buttons))
        self.assertEqual(buttons[0].url, "https://panel.example.com/users")
        self.assertTrue(buttons[-1].url.startswith("https://t.me/pg_main_bot?start=nb_"))
        token = buttons[-1].url.rsplit("nb_", 1)[1]
        async with self.Session() as session:
            handoff = await open_handoff(session, token, telegram_id=7001)
        self.assertEqual(handoff.text, "text")
        self.assertEqual(handoff.markup.inline_keyboard[0][0].callback_data, "adm:users:view:1")

    async def test_the_test_message_lists_admins_who_must_start_the_bot(self) -> None:
        await self.route("notify_new_member")
        self.notify_bot.send_message = AsyncMock(side_effect=[
            MagicMock(), TelegramForbiddenError(method=MagicMock(), message="bot can't initiate"),
        ])
        async with self.Session() as session:
            result = await notify_bot.send_test(session, list(ADMINS))
        self.assertEqual((result.reached, result.missed), ([7001], [7002]))
        ok, err = flash_for_test(result)
        self.assertIn("۷۰۰۲", ok)
        self.assertEqual(err, "")


class LinkButtonTests(PostgresTestCase):
    async def test_only_link_buttons_survive(self) -> None:
        markup = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="a", callback_data="x")],
            [InlineKeyboardButton(text="b", url="https://example.com")],
        ])
        kept = notify_bot.link_buttons_only(markup)
        self.assertEqual([[b.text for b in row] for row in kept.inline_keyboard], [["b"]])
        self.assertIsNone(notify_bot.link_buttons_only(InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="a", callback_data="x")]])))


class NotifyBotRouteTests(RoutesHarness):
    async def test_only_the_owner_can_use_the_notification_bot_routes(self) -> None:
        for path in ("/notifications/bot/connect", "/notifications/bot/test",
                     "/notifications/bot/routes", "/notifications/bot/disconnect"):
            response = await self.call(SHOP_SESSION, "POST", path)
            self.assertEqual(response.status_code, 303, path)
            self.assertEqual(response.headers["location"], "/home", path)

    async def test_a_refused_token_comes_back_as_a_message_never_echoing_the_token(self) -> None:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token"
        response = await self.client.post(
            "/notifications/bot/connect", data={"token": "999:bad-secret-value"},
            headers={"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"},
        )
        self.assertEqual(response.status_code, 303)
        location = response.headers["location"]
        self.assertTrue(location.startswith("/settings?tab=notifications&section=bot&err="))
        self.assertNotIn("bad-secret-value", location)

    async def test_the_section_renders_for_the_owner(self) -> None:
        response = await self.call(OWNER_SESSION, "GET", "/settings?tab=notifications&section=bot")
        self.assertEqual(response.status_code, 200)
        self.assertIn("اعلان‌های این ربات", response.text)
        self.assertIn("/notifications/bot/connect", response.text)
