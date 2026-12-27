"""Simple choices in the bots take one tap instead of typing.

A two-way choice (duplicate receipts) is a button that switches in place; a one-value select
explains instead of saving nothing. Under a typed prompt, a quick-answer button (unlimited, off,
no cap, an hour) is handled exactly as typed text by the prompt's own handler, and a button from a
prompt that is no longer open does nothing.
"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import DeleteMessage
from aiogram.types import Chat, Message, Update, User

import re

from app.bot import bot_routers, form_wizard, nav_input
from app.bot.form_wizard import WIZARDS, Step, Wizard
from app.bot.handlers import admin_settings, quick_answers, reseller_settings
from app.bot.screen_replay import TAPPED_MESSAGE_ID, is_replayed
from app.services import bot_feedback_texts as feedback
from app.services.bot_setting_values import (
    HOUR_KEYS,
    NUMBER_BOUNDS,
    ONLY_ONE_CHOICE,
    SELECT_OPTIONS,
    ZERO_MEANINGS,
    number_quick_answers,
    parse_number_setting,
)
from app.db.models import Plan
from app.services.users import SETTING_GROUPS, clear_settings_cache, get_setting, set_setting
from tests.chat_sim import ChatSim

OWNER_TG = 6931
# A label or help text that gives 0 a meaning («۰ = خاموش», «۰ یعنی …»).
ZERO_SAYS = re.compile(r"[۰0]\s*(=|یعنی)")


def _callbacks(shown) -> list[str]:
    return [data for row in shown.inline for _, data in row]


class ChoiceFieldTests(unittest.TestCase):
    def test_duplicate_receipts_is_a_two_way_button_in_both_bots(self) -> None:
        for fields in (admin_settings.FIELDS, reseller_settings.FIELDS):
            self.assertEqual(fields["receipt_dup_policy"][2], "select")
        self.assertEqual([value for value, _label in SELECT_OPTIONS["receipt_dup_policy"]], ["warn", "block"])

    def test_every_zero_meaning_and_hour_is_a_valid_typed_value(self) -> None:
        for key in (*ZERO_MEANINGS, *HOUR_KEYS):
            with self.subTest(key=key):
                self.assertIn(key, NUMBER_BOUNDS)
                answers = number_quick_answers(key)
                self.assertTrue(answers)
                for _label, value in answers:
                    parse_number_setting(key, value)
        self.assertEqual(len(number_quick_answers("backup_schedule_hour")), 24)
        self.assertEqual(number_quick_answers("billing_tick_minutes"), ())

    def test_quick_buttons_fit_callback_limits_and_rows(self) -> None:
        answers = tuple(nav_input.QuickAnswer(*answer) for answer in number_quick_answers("admin_daily_report_hour"))
        rows = nav_input.quick_answer_rows(answers)
        self.assertEqual(len(rows), 6)
        for row in rows:
            for button in row:
                self.assertLessEqual(len(button.callback_data.encode()), 64)


class QuickAnswerGuardTests(unittest.IsolatedAsyncioTestCase):
    async def state(self, spec: dict | None) -> FSMContext:
        state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=5, user_id=5))
        await state.set_state("S:value")
        await state.update_data({nav_input.QUICK_ANSWERS_KEY: spec})
        return state

    def callback(self, data: str, message_id: int = 40) -> MagicMock:
        return MagicMock(data=data, answer=AsyncMock(), message=MagicMock(message_id=message_id))

    async def test_a_stale_or_forged_button_replays_nothing(self) -> None:
        spec = {"state": "S:value", "prompt": 40, "values": ["0"]}
        cases = [
            (spec, self.callback("qa:0", message_id=41)),  # another message's button
            ({**spec, "state": "Other:value"}, self.callback("qa:0")),  # a later prompt
            (spec, self.callback("qa:1")),  # no such answer
            (spec, self.callback("qa:x")),
            (None, self.callback("qa:0")),  # the prompt is closed
        ]
        for stored, callback in cases:
            with self.subTest(stored=stored, data=callback.data), patch.object(
                quick_answers, "replay_text", AsyncMock()
            ) as replayed:
                await quick_answers.quick_answer(callback, await self.state(stored))
                replayed.assert_not_awaited()
                callback.answer.assert_awaited_once_with(feedback.INVALID, show_alert=True)

    async def test_the_open_prompt_gets_the_stored_value(self) -> None:
        callback = self.callback("qa:1")
        spec = {"state": "S:value", "prompt": 40, "values": ["0", "نامحدود"]}
        with patch.object(quick_answers, "replay_text", AsyncMock(return_value=True)) as replayed:
            await quick_answers.quick_answer(callback, await self.state(spec))
        self.assertEqual(replayed.await_args.kwargs["text"], "نامحدود")

    def test_a_tapped_message_is_not_counted_as_typed(self) -> None:
        chat = Chat(id=5, type="private")
        person = User(id=5, is_bot=False, first_name="p")
        now = datetime.now(timezone.utc)
        tapped = Message(message_id=TAPPED_MESSAGE_ID, date=now, chat=chat, from_user=person, text="0")
        typed = Message(message_id=12, date=now, chat=chat, from_user=person, text="0")
        self.assertTrue(is_replayed(Update(update_id=1, message=tapped)))
        self.assertFalse(is_replayed(Update(update_id=2, message=typed)))


class OwnerBotFlowTests(unittest.IsolatedAsyncioTestCase):
    """The real dispatcher: middlewares, gates and the settings handler run unchanged."""

    async def asyncSetUp(self) -> None:
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(OWNER_TG)
        await self.sim.start(owner=True)
        self.addAsyncCleanup(self.sim.stop)
        await self.sim.type("/start")

    def last_bot(self):
        return [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]

    async def setting(self, key: str) -> str:
        clear_settings_cache()
        async with self.sim.Session() as session:
            return await get_setting(session, key)

    async def test_an_off_button_saves_zero_like_typing_it(self) -> None:
        async with self.sim.Session() as session:
            await set_setting(session, "trial_min_account_minutes", "30")
            await session.commit()
        clear_settings_cache()
        await self.sim._tap(self.last_bot(), "adm:st:edit:trial_min_account_minutes")
        prompt = self.last_bot()
        self.assertIn("qa:0", _callbacks(prompt))
        await self.sim.tap("خاموش (۰)")
        self.assertEqual(await self.setting("trial_min_account_minutes"), "0")
        self.assertNotIn("qa:0", _callbacks(self.last_bot()))
        deleted = [m.message_id for m in self.sim.telegram.requests if isinstance(m, DeleteMessage)]
        self.assertNotIn(TAPPED_MESSAGE_ID, deleted)
        # The prompt is closed: its button from before cannot save again.
        await self.sim._tap(prompt, "qa:0")
        self.assertEqual(await self.setting("trial_min_account_minutes"), "0")

    async def test_an_hour_is_picked_from_the_grid(self) -> None:
        await self.sim._tap(self.last_bot(), "adm:st:edit:admin_daily_report_hour")
        await self.sim.tap("۰۷:۰۰")
        self.assertEqual(await self.setting("admin_daily_report_hour"), "7")

    async def test_duplicate_receipts_switch_with_one_tap(self) -> None:
        await self.sim._tap(self.last_bot(), "adm:st:sel:receipt_dup_policy")
        self.assertEqual(await self.setting("receipt_dup_policy"), "block")
        await self.sim._tap(self.last_bot(), "adm:st:sel:receipt_dup_policy")
        self.assertEqual(await self.setting("receipt_dup_policy"), "warn")

    async def test_a_one_value_select_explains_and_saves_nothing(self) -> None:
        one_choice = {"receipt_dup_policy": (("warn", "هشدار"),)}
        with (
            patch.dict(admin_settings.SELECT_CYCLE_OPTIONS, one_choice),
            patch.object(admin_settings, "set_setting", AsyncMock()) as saved,
        ):
            await self.sim._tap(self.last_bot(), "adm:st:sel:receipt_dup_policy")
        saved.assert_not_awaited()
        self.assertIn(ONLY_ONE_CHOICE, self.sim.telegram.alerts)


class OneTapGuardTests(unittest.TestCase):
    """Keeps new settings and forms from asking people to type a special value again."""

    @classmethod
    def setUpClass(cls) -> None:
        bot_routers()  # imports every handler module, so every form is registered

    def test_every_web_choice_is_a_button_in_the_bots(self) -> None:
        web_kinds = {field[0]: field[2] for fields in SETTING_GROUPS.values() for field in fields}
        for fields in (admin_settings.FIELDS, reseller_settings.FIELDS):
            for key, meta in fields.items():
                if web_kinds.get(key) == "select":
                    with self.subTest(key=key):
                        self.assertEqual(meta[2], "select")

    def test_every_number_setting_where_zero_means_something_has_its_button(self) -> None:
        helps = {field[0]: str(field[3]) for fields in SETTING_GROUPS.values() for field in fields if len(field) > 3}
        for fields in (admin_settings.FIELDS, reseller_settings.FIELDS):
            for key, meta in fields.items():
                said = f"{meta[1]} {helps.get(key, '')}"
                if meta[2] == "number" and ZERO_SAYS.search(said):
                    with self.subTest(key=key):
                        self.assertIn(key, ZERO_MEANINGS)

    def test_every_form_step_where_zero_or_dash_means_something_has_its_button(self) -> None:
        for wizard in WIZARDS.values():
            for step in wizard.steps:
                if step.is_choice or not (ZERO_SAYS.search(step.prompt) or "«-»" in step.prompt):
                    continue
                with self.subTest(wizard=wizard.key, step=step.field):
                    self.assertTrue(step.quick)
                    for answer in step.quick:
                        step.parse(answer.value)


class FormQuickAnswerTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_typed_form_step_shows_its_quick_answers(self) -> None:
        step = Step("value", "سقف", "سقف (۰ = بدون سقف)", parse=int, quick=(nav_input.zero_answer("بدون سقف"),))
        wizard = Wizard(key="tq", title="t", steps=(step,), authorize=AsyncMock(), submit=AsyncMock(),
                        back=lambda _actor: "x:y")
        state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=5, user_id=5))
        with patch.object(form_wizard, "ask_text", AsyncMock()) as asked:
            await form_wizard._ask(MagicMock(), state, MagicMock(), wizard=wizard, actor=None, values={}, index=0)
        self.assertEqual(asked.await_args.kwargs["quick"], step.quick)


class PlanDescriptionClearTests(unittest.IsolatedAsyncioTestCase):
    """Telegram cannot send an empty message: the clear button is the only way to remove a description."""

    async def asyncSetUp(self) -> None:
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(OWNER_TG)
        await self.sim.start(owner=True)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            plan = Plan(name="پلن", price=1000, duration_days=30, description="قدیمی", is_active=True)
            session.add(plan)
            await session.commit()
            self.plan_id = int(plan.id)
        await self.sim.type("/start")

    async def test_the_clear_button_removes_the_description(self) -> None:
        panel = [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]
        await self.sim._tap(panel, f"adm:plan:edit:desc:{self.plan_id}")
        await self.sim.tap("🗑 پاک کردن")
        async with self.sim.Session() as session:
            plan = await session.get(Plan, self.plan_id)
        self.assertIsNone(plan.description)


if __name__ == "__main__":
    unittest.main()
