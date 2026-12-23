"""The assistant in the bot: on the owner's menu only while on, escaped answers, and nothing for anyone else."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message

from app.bot.admin_menu import admin_home_keyboard
from app.bot.handlers import assistant
from app.db.models import BotUser
from app.services.assistant_actions import ALREADY_DECIDED
from app.services.assistant_cards import Card, CardKind
from app.services.assistant_chat import OFF, Answer
from app.services.assistant_settings import ENABLED_KEY
from tests.assistant_support import OWNER_STAFF, AssistantCase, FakeProvider, say, use


def callbacks(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class BotAssistantTests(AssistantCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=9, user_id=9))
        self.is_owner = AsyncMock(return_value=True)
        self.shown = AsyncMock()
        for target, value in (
            ("app.bot.handlers.command_center.is_bot_owner_principal", self.is_owner),
            ("app.bot.handlers.assistant.SessionLocal", self.Session),
            ("app.bot.handlers.assistant.safe_edit_text", self.shown),
            ("app.bot.handlers.assistant.owner_staff", AsyncMock(return_value=dict(OWNER_STAFF))),
            ("app.services.assistant_changes.notify_account_edit", AsyncMock()),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def tap(self, data: str, **options: object) -> MagicMock:
        callback = MagicMock(data=data, answer=AsyncMock())
        async with self.Session() as session:
            with patch.object(assistant, "ask_text", AsyncMock()) as asked:
                await assistant.open_assistant(callback, session, await session.get(BotUser, 1), self.state, **options)
        callback.asked = asked
        return callback

    async def write(self, text: str, **options: object) -> MagicMock:
        await self.state.set_state(assistant.AssistantStates.question)
        message = MagicMock(text=text, answer=AsyncMock(return_value=SimpleNamespace()), delete=AsyncMock())
        async with self.Session() as session:
            await assistant.answer_question(message, session, await session.get(BotUser, 1), self.state, **options)
        return message

    async def test_the_menu_has_the_button_only_while_it_is_on(self) -> None:
        self.assertNotIn("ai:open", callbacks(admin_home_keyboard({})))
        self.assertNotIn("ai:open", callbacks(admin_home_keyboard({ENABLED_KEY: "0"})))
        self.assertIn("ai:open", callbacks(admin_home_keyboard({ENABLED_KEY: "1"})))

    async def test_an_old_button_says_it_is_off(self) -> None:
        callback = await self.tap("ai:open")
        callback.answer.assert_awaited_once_with(OFF, show_alert=True)
        callback.asked.assert_not_awaited()

    async def test_opening_asks_nothing_of_a_provider(self) -> None:
        await self.connect()
        provider = FakeProvider()
        with provider.patch():
            callback = await self.tap("ai:open")
        callback.asked.assert_awaited_once()
        self.assertEqual(provider.requests, [])

    async def test_everyone_else_is_refused(self) -> None:
        await self.connect()
        provider = FakeProvider()
        with provider.patch():
            shop_bot = await self.tap("ai:open", is_reseller_bot=True)
            self.is_owner.return_value = False
            customer = await self.tap("ai:open")
            message = await self.write("فروش امروز")
        for callback in (shop_bot, customer):
            callback.asked.assert_not_awaited()
        self.shown.assert_not_awaited()
        self.assertEqual((provider.requests, await self.state.get_state()), ([], None))
        message.answer.assert_awaited_once()

    async def test_an_answer_has_buttons_that_open_the_results(self) -> None:
        await self.connect()
        with FakeProvider(use("find_customers", {"query": "رضایی"}), say("پیدا شد.")).patch():
            await self.write("رضایی رو پیدا کن")
        (_waiting, body), options = self.shown.await_args
        self.assertIn("علی رضایی", body)
        self.assertIn("adm:users:view:1", callbacks(options["reply_markup"]))
        self.assertEqual(await self.state.get_state(), assistant.AssistantStates.question.state)

    async def decide(self, data: str, **options: object) -> MagicMock:
        message = MagicMock(spec=Message, html_text="آماده است", reply_markup=self.shown.await_args.kwargs["reply_markup"])
        callback = MagicMock(data=data, answer=AsyncMock(), message=message)
        async with self.Session() as session:
            await assistant.decide_prepared_change(callback, session, await session.get(BotUser, 1), **options)
        return callback

    async def is_blocked(self) -> bool:
        async with self.Session() as session:
            return bool((await session.get(BotUser, 1)).is_blocked)

    async def test_a_prepared_change_needs_the_owners_tap(self) -> None:
        await self.connect()
        with FakeProvider(use("change_customer_block", {"customer_id": 1, "state": "blocked"})).patch():
            await self.write("علی رضایی رو مسدود کن")
        approve, reject = callbacks(self.shown.await_args.kwargs["reply_markup"])[:2]
        self.assertRegex(approve + reject, r"^ai:do:\d+ai:no:\d+$")
        refused = await self.decide(approve, is_reseller_bot=True)
        self.is_owner.return_value = False
        await self.decide(approve)
        self.is_owner.return_value = True
        await self.decide("ai:do:12x")
        self.assertFalse(await self.is_blocked())
        refused.answer.assert_awaited_once()
        await self.decide(approve)
        self.assertTrue(await self.is_blocked())
        (_message, body), options = self.shown.await_args
        self.assertIn("انجام شد", body)
        self.assertNotIn(approve, callbacks(options["reply_markup"]))
        self.assertIn("ai:new", callbacks(options["reply_markup"]))
        shown = self.shown.await_count
        late = await self.decide(reject)
        late.answer.assert_awaited_once_with(ALREADY_DECIDED, show_alert=True)
        self.assertEqual(self.shown.await_count, shown)

    async def test_a_link_is_deleted_from_the_chat(self) -> None:
        await self.switch(True)
        message = await self.write("https://sub.example.com/sub/PlatformTokenAbcdef0123456789ABCDEF-_xyz")
        message.delete.assert_awaited()

    async def test_a_crash_ends_with_a_safe_line(self) -> None:
        await self.connect()
        with patch.object(assistant, "ask", AsyncMock(side_effect=RuntimeError("secret detail"))), self.assertLogs(level="ERROR"):
            await self.write("سلام")
        self.assertEqual(self.shown.await_args.args[1], assistant.FAILED)

    def test_a_report_opens_its_own_period_and_a_long_answer_fits_a_message(self) -> None:
        cards = (Card(CardKind.REPORT, "گزارش", target="month"),
                 *(Card(CardKind.TICKET, "م" * 255, "ن" * 255, "باز", n) for n in range(1, 8)))
        body, markup = assistant.answer_panel(Answer("ج" * 3000, cards, "k", "ه" * 260), {})
        self.assertIn("adm:reports:month", callbacks(markup))
        self.assertLessEqual(len(body.replace("<b>", "").replace("</b>", "")), 4096)

    def test_hostile_names_are_escaped_and_callbacks_fit(self) -> None:
        cards = (
            Card(CardKind.CUSTOMER, "<b>x</b>", "a & b", entity_id=2**31), Card(CardKind.SERVICE, "s", entity_id=2**31),
            Card(CardKind.PAYMENT, "رسید", entity_id=1), Card(CardKind.PLACE, "دور", target="x" * 65),
        )
        body, markup = assistant.answer_panel(Answer("<a href='x'>", cards, "k", "<i>"), {})
        self.assertNotIn("<b>x</b>", body)
        self.assertNotIn("<a href", body)
        found = callbacks(markup)
        self.assertEqual(found[:2], [f"adm:users:view:{2**31}", "adm:payments"])
        self.assertTrue(all(len(data.encode()) <= 64 for data in found))
