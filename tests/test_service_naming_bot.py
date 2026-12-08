"""The customer's own service name in the bot (list, card, «✏️ نام‌گذاری سرویس») and on staff screens."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot import keyboards as kb
from app.bot.handlers import service_naming
from app.bot.nav_inline import SERVICE_NAME_PREFIX, service_more_keyboard
from app.db.models import Base, BotUser, UserService
from app.services import bot_feedback_texts as feedback
from app.services.bot_user_admin import ServiceSnapshot, snapshot_telegram_lines
from app.services.formatting import service_card
from app.services.service_card_rich import build_service_card_rich
from app.services.service_preferences import DISPLAY_NAME_MAX
from app.services.user_search import service_owner_clause
from app.services.users import reset_shop_reseller_id, set_shop_reseller_id
from tests.postgres_support import scoped_async_engine

CUSTOMER, OTHER, SHOP = 1, 2, 3
CHAT = 501
HOSTILE = "<b>x</b>&"


def _buttons(markup) -> list[tuple[str, str]]:
    return [(b.text, b.callback_data) for row in markup.inline_keyboard for b in row]


def _snapshot(service) -> ServiceSnapshot:
    return ServiceSnapshot(
        service=service, pg=None, status_fa="فعال", used_text="1", limit_text="2", volume_text="1 از 2",
        remain_gb_text="1", days_left=3, expire_text="—", subscription_url=None,
    )


class ServiceNameDisplayTests(unittest.TestCase):
    def test_list_buttons_show_the_customers_name_and_fall_back_to_the_panel_username(self) -> None:
        named = SimpleNamespace(id=7, pg_username="clk_ali2_x", display_name="گوشی مامان", quota_synced_at=None)
        plain = SimpleNamespace(id=8, pg_username="clk_ali3_x", display_name=None, quota_synced_at=None)
        texts = [text for text, _ in _buttons(kb.services_keyboard([named, plain]))]
        self.assertTrue(texts[0].endswith("گوشی مامان"), texts)
        self.assertNotIn("clk_ali2_x", texts[0])
        self.assertTrue(texts[1].endswith("clk_ali3_x"), texts)

    def test_the_service_card_shows_the_customers_name_escaped_above_the_username(self) -> None:
        info = {"username": "clk_a", "status": "active", "display_name": HOSTILE}
        lines = service_card(info).split("\n")
        self.assertEqual(lines[0], "📝 <b>&lt;b&gt;x&lt;/b&gt;&amp;</b>")
        self.assertNotIn("📝", service_card({"username": "clk_a", "status": "active"}))

    def test_the_rich_card_shows_the_customers_name(self) -> None:
        rich = build_service_card_rich({"username": "clk_a", "status": "active", "display_name": "لپ‌تاپ"}, ui={})
        self.assertEqual(rich.blocks[1].text[1].text, "لپ‌تاپ")
        plain = build_service_card_rich({"username": "clk_a", "status": "active"}, ui={})
        self.assertEqual(len(plain.blocks), len(rich.blocks) - 1)

    def test_staff_service_screen_shows_the_customers_name_escaped_and_nothing_without_one(self) -> None:
        named = SimpleNamespace(id=5, pg_username="clk_a", display_name=HOSTILE, plan=None)
        text = snapshot_telegram_lines(_snapshot(named))
        self.assertIn("نام انتخابی مشتری", text)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;&amp;", text)
        self.assertNotIn(HOSTILE, text)
        plain = SimpleNamespace(id=5, pg_username="clk_a", display_name=None, plan=None)
        self.assertNotIn("نام انتخابی مشتری", snapshot_telegram_lines(_snapshot(plain)))

    def test_more_menu_offers_naming_first(self) -> None:
        first = _buttons(service_more_keyboard(9))[0]
        self.assertEqual(first[1], f"{SERVICE_NAME_PREFIX}9")


class ServiceNamingFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.session.add_all([
            BotUser(id=CUSTOMER, telegram_id=101, referral_code="a", role="user"),
            BotUser(id=OTHER, telegram_id=102, referral_code="b", role="user"),
            BotUser(id=SHOP, telegram_id=103, referral_code="s", role="reseller"),
        ])
        await self.session.flush()
        self.session.add_all([
            UserService(id=10, bot_user_id=CUSTOMER, pg_user_id=110, pg_username="mine"),
            UserService(id=11, bot_user_id=CUSTOMER, pg_user_id=111, pg_username="shop-sold", shop_id=SHOP),
            UserService(id=20, bot_user_id=OTHER, pg_user_id=120, pg_username="theirs", display_name="کار"),
        ])
        await self.session.commit()
        self.shop_token = set_shop_reseller_id(None)
        self.state = FSMContext(MemoryStorage(), StorageKey(bot_id=77, chat_id=CHAT, user_id=CHAT))
        self.ask = AsyncMock()
        self.finish = AsyncMock()
        self.patches = [
            patch.object(service_naming, "ask_text", self.ask),
            patch.object(service_naming, "finish_text_step", self.finish),
            patch.object(service_naming, "safe_edit_text", AsyncMock()),
            patch.object(service_naming, "get_all_settings", AsyncMock(return_value={})),
        ]
        for p in self.patches:
            p.start()

    async def asyncTearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        reset_shop_reseller_id(self.shop_token)
        await self.session.close()
        await self.engine.dispose()

    async def user(self, user_id: int = CUSTOMER) -> BotUser:
        return await self.session.get(BotUser, user_id)

    async def stored_name(self, service_id: int) -> str | None:
        self.session.expire_all()
        return (await self.session.get(UserService, service_id)).display_name

    def callback(self, data: str) -> MagicMock:
        callback = MagicMock(spec=CallbackQuery)
        callback.data = data
        callback.answer = AsyncMock()
        callback.message = MagicMock(spec=Message)
        return callback

    def message(self, text: str | None) -> MagicMock:
        message = MagicMock(spec=Message)
        message.text = text
        message.answer = AsyncMock()
        return message

    async def send_name(self, text: str, *, user_id: int = CUSTOMER) -> MagicMock:
        message = self.message(text)
        await service_naming.save_service_name(message, self.state, self.session, await self.user(user_id))
        return message

    async def test_the_owner_names_a_service_and_the_confirmation_escapes_it(self) -> None:
        await service_naming.ask_service_name(self.callback(f"{SERVICE_NAME_PREFIX}10"), self.session, await self.user(), self.state)
        self.ask.assert_awaited_once()
        await self.send_name(HOSTILE)
        self.assertEqual(await self.stored_name(10), HOSTILE)
        shown = self.finish.await_args.kwargs["text"]
        self.assertIn("&lt;b&gt;x&lt;/b&gt;&amp;", shown)
        self.assertNotIn(HOSTILE, shown)
        self.assertIsNone(await self.state.get_state())

    async def test_another_customers_or_another_shops_service_cannot_be_opened_for_naming(self) -> None:
        for service_id in (20, 11):
            with self.subTest(service_id=service_id):
                callback = self.callback(f"{SERVICE_NAME_PREFIX}{service_id}")
                await service_naming.ask_service_name(callback, self.session, await self.user(), self.state)
                callback.answer.assert_awaited_once_with(feedback.NOT_FOUND, show_alert=True)
        self.ask.assert_not_awaited()

    async def test_a_tampered_service_in_the_saved_step_is_left_alone(self) -> None:
        await self.state.set_state(service_naming.ServiceNamingStates.name)
        for service_id in (20, 11):
            with self.subTest(service_id=service_id):
                await self.state.update_data(**{service_naming.SERVICE_KEY: service_id})
                await self.state.set_state(service_naming.ServiceNamingStates.name)
                message = await self.send_name("stolen")
                message.answer.assert_awaited_once_with(feedback.NOT_FOUND)
        self.assertEqual(await self.stored_name(20), "کار")
        self.assertIsNone(await self.stored_name(11))

    async def test_a_too_long_name_keeps_the_prompt_and_changes_nothing(self) -> None:
        await service_naming.ask_service_name(self.callback(f"{SERVICE_NAME_PREFIX}10"), self.session, await self.user(), self.state)
        await self.state.set_state(service_naming.ServiceNamingStates.name)
        message = await self.send_name("a" * (DISPLAY_NAME_MAX + 1))
        message.answer.assert_awaited_once()
        self.assertIsNone(await self.stored_name(10))
        self.assertEqual(await self.state.get_state(), service_naming.ServiceNamingStates.name.state)
        self.finish.assert_not_awaited()

    async def test_a_photo_instead_of_text_keeps_the_saved_name(self) -> None:
        await service_naming.ask_service_name(self.callback(f"{SERVICE_NAME_PREFIX}20"), self.session, await self.user(OTHER), self.state)
        await self.state.set_state(service_naming.ServiceNamingStates.name)
        message = self.message(None)
        await service_naming.save_service_name(message, self.state, self.session, await self.user(OTHER))
        message.answer.assert_awaited_once_with(service_naming.TEXT_ONLY)
        self.assertEqual(await self.stored_name(20), "کار")
        self.assertEqual(await self.state.get_state(), service_naming.ServiceNamingStates.name.state)

    async def test_the_clear_button_removes_the_name_only_for_the_owner(self) -> None:
        stranger = self.callback(f"{service_naming.CLEAR_PREFIX}20")
        await service_naming.clear_service_name(stranger, self.session, await self.user(), self.state)
        stranger.answer.assert_awaited_once_with(feedback.NOT_FOUND, show_alert=True)
        self.assertEqual(await self.stored_name(20), "کار")

        owner = self.callback(f"{service_naming.CLEAR_PREFIX}20")
        await self.state.set_state(service_naming.ServiceNamingStates.name)
        await service_naming.clear_service_name(owner, self.session, await self.user(OTHER), self.state)
        self.assertIsNone(await self.stored_name(20))
        self.assertIsNone(await self.state.get_state())

    async def test_a_malformed_service_id_is_refused(self) -> None:
        for data in (f"{SERVICE_NAME_PREFIX}abc", f"{SERVICE_NAME_PREFIX}-1", f"{SERVICE_NAME_PREFIX}99999999999"):
            with self.subTest(data=data):
                callback = self.callback(data)
                await service_naming.ask_service_name(callback, self.session, await self.user(), self.state)
                callback.answer.assert_awaited_once_with(feedback.NOT_FOUND, show_alert=True)

    async def test_staff_search_finds_the_owner_by_the_customers_name_only_inside_the_shop(self) -> None:
        self.session.add(UserService(id=12, bot_user_id=CUSTOMER, pg_user_id=112, pg_username="s2",
                                     shop_id=SHOP, display_name="گوشی مامان"))
        await self.session.commit()
        query = select(BotUser.id).where(service_owner_clause("گوشی مامان", shop_id=SHOP))
        self.assertEqual(list(await self.session.scalars(query)), [CUSTOMER])
        platform = select(BotUser.id).where(service_owner_clause("گوشی مامان", shop_id=None))
        self.assertEqual(list(await self.session.scalars(platform)), [])


if __name__ == "__main__":
    unittest.main()
