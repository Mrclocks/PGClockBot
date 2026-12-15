"""A buttonless answer in a private chat always ends with «بازگشت»."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from aiogram.methods import EditMessageText, SendMessage, SendPhoto
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.bot import chat_cleanup
from app.bot.chat_cleanup import ThrowawayLog
from app.bot.dead_end_guard import Answers, back_target, note_request
from app.bot.nav_input import CANCEL_CODE_KEY
from app.db.models import BotUser
from app.services.chat_records import keep_sent
from tests.chat_sim import ChatSim
from tests.postgres_support import add_rows

CUSTOMER = 11
BOT = 1
CHAT = 100
BUTTONS = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="x", callback_data="x")]])


def _sent(message_id: int) -> MagicMock:
    from aiogram.types import Message

    result = MagicMock(spec=Message)
    result.message_id = message_id
    return result


class NoteRequestTests(unittest.TestCase):
    def setUp(self) -> None:
        patcher = patch.object(chat_cleanup, "_kept", ThrowawayLog())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.answers = Answers(bot_id=BOT, chat_id=CHAT)

    def test_a_plain_text_answer_is_the_candidate(self) -> None:
        note_request(self.answers, BOT, SendMessage(chat_id=CHAT, text="عدد معتبر بفرستید"), _sent(5))
        self.assertEqual(self.answers.bare_id, 5)
        self.assertFalse(self.answers.has_buttons)

    def test_an_answer_with_buttons_means_the_update_is_not_a_dead_end(self) -> None:
        note_request(self.answers, BOT, SendMessage(chat_id=CHAT, text="خطا"), _sent(5))
        note_request(self.answers, BOT, SendMessage(chat_id=CHAT, text="panel", reply_markup=BUTTONS), _sent(6))
        self.assertTrue(self.answers.has_buttons)

    def test_an_edit_that_drops_the_buttons_is_a_candidate(self) -> None:
        note_request(self.answers, BOT, EditMessageText(chat_id=CHAT, message_id=9, text="یافت نشد"), True)
        self.assertEqual(self.answers.bare_id, 9)

    def test_other_chats_other_bots_and_records_are_ignored(self) -> None:
        note_request(self.answers, BOT, SendMessage(chat_id=200, text="سفارش جدید"), _sent(5))
        note_request(self.answers, 2, SendMessage(chat_id=CHAT, text="x"), _sent(6))
        with keep_sent():
            note_request(self.answers, BOT, SendMessage(chat_id=CHAT, text="vless://…"), _sent(7))
        chat_cleanup.mark_kept((BOT, CHAT), 8)
        note_request(self.answers, BOT, EditMessageText(chat_id=CHAT, message_id=8, text="✅ پرداخت شد"), True)
        note_request(self.answers, BOT, SendPhoto(chat_id=CHAT, photo="qr"), _sent(9))
        self.assertIsNone(self.answers.bare_id)


class _State:
    def __init__(self, state: str | None, data: dict) -> None:
        self._state, self._data = state, data

    async def get_state(self) -> str | None:
        return self._state

    async def get_data(self) -> dict:
        return self._data


class BackTargetTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_open_input_step_goes_back_through_its_cancel(self) -> None:
        import app.bot.staff_cancel  # noqa: F401 - registers the staff cancel codes
        from app.bot.nav_input import CANCEL_REGISTRY

        code = next(iter(CANCEL_REGISTRY))
        target = await back_target(_State("S:step", {CANCEL_CODE_KEY: code}), "nv:adm:home")
        self.assertEqual(target, f"nv:cancel:{code}")

    async def test_an_unknown_cancel_code_is_never_trusted(self) -> None:
        target = await back_target(_State("S:step", {CANCEL_CODE_KEY: "nope"}), None)
        self.assertEqual(target, "menu:home")

    async def test_without_a_step_the_panel_before_the_tap_or_the_menu(self) -> None:
        self.assertEqual(await back_target(_State(None, {}), "adm:users:list:0"), "adm:users:list:0")
        self.assertEqual(await back_target(None, None), "menu:home")


class WrongInputFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(6711)
        await self.sim.start(owner=True)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            await add_rows(session, [BotUser(id=CUSTOMER, telegram_id=7111, referral_code="c11", wallet_balance=10_000)])
            await session.commit()
        await self.sim.type("/start")

    async def test_a_wrong_amount_shows_back_and_back_leaves_the_step(self) -> None:
        anchor = [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]
        await self.sim._tap(anchor, f"adm:users:wcredit:{CUSTOMER}")
        await self.sim.type("abc")
        error = [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]
        self.assertIn("عدد صحیح", error.text)
        # «بازگشت» to the step, above the main menu the screen rules give every message.
        self.assertEqual(len(error.buttons()), 2, self.sim.screen())
        self.assertTrue(error.inline[0][0][1].startswith("nv:cancel:"))
        self.assertEqual(error.inline[1][0][1], "menu:main")

        await self.sim.tap(error.buttons()[0])
        card = [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]
        self.assertIn(f"adm:users:wcredit:{CUSTOMER}", [data for row in card.inline for _, data in row])
        await self.sim.type("4000")
        async with self.sim.Session() as session:
            self.assertEqual(int((await session.get(BotUser, CUSTOMER)).wallet_balance), 10_000)

    async def test_a_correct_amount_keeps_its_own_screen(self) -> None:
        anchor = [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]
        await self.sim._tap(anchor, f"adm:users:wcredit:{CUSTOMER}")
        prompt = [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]
        await self.sim.type("4000")
        await self.sim.type("اصلاح موجودی")
        async with self.sim.Session() as session:
            self.assertEqual(int((await session.get(BotUser, CUSTOMER)).wallet_balance), 14_000)
        self.assertTrue(prompt.buttons())


if __name__ == "__main__":
    unittest.main()


class CrashNoticeTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_crash_notice_leads_back_to_the_menu(self) -> None:
        from unittest.mock import AsyncMock

        from aiogram.types import Message

        from app.bot.middlewares import ErrorLogMiddleware

        message = MagicMock(spec=Message)
        message.answer = AsyncMock()

        async def broken(event, data):
            raise RuntimeError("boom")

        with patch("app.bot.middlewares._reply_message", return_value=message):
            await ErrorLogMiddleware()(broken, MagicMock(), {})
        markup = message.answer.await_args.kwargs["reply_markup"]
        self.assertEqual(markup.inline_keyboard[0][0].callback_data, "menu:home")
