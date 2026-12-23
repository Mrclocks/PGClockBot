"""A menu tap dressed as an inline tap opens typed prompts like a real inline tap."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import app.bot.staff_cancel  # noqa: F401  (registers the staff cancel codes)
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from app.bot.handlers.admin_plan_editor import adm_plan_add
from app.bot.handlers.reseller_plans import ResellerPlanStates
from app.bot.nav_input import PROMPT_MSG_ID, ask_text
from app.bot.soft_callback import SoftCallback, is_tap
from app.db.models import Role


def _bubble(*, message_id: int = 41) -> MagicMock:
    bubble = MagicMock(from_user=SimpleNamespace(is_bot=True, id=1), chat=SimpleNamespace(id=5), bot=AsyncMock())
    bubble.message_id = message_id
    bubble.edit_text = AsyncMock()
    bubble.answer = AsyncMock()
    return bubble


def _state() -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=5, user_id=5))


class SoftCallbackPromptTests(unittest.IsolatedAsyncioTestCase):
    async def _ask(self, bubble: MagicMock, state: FSMContext, *, edit: bool) -> object:
        return await ask_text(
            SoftCallback(bubble, "res:plan:add"), state, prompt="نام پلن را بفرستید",
            cancel_code="rs_pln", fsm_state=ResellerPlanStates.name, edit=edit,
        )

    async def test_prompt_replaces_the_waiting_bubble(self) -> None:
        bubble, state = _bubble(), _state()
        shown = await self._ask(bubble, state, edit=True)
        self.assertIs(shown, bubble)
        self.assertEqual(bubble.edit_text.await_args.args[0], "نام پلن را بفرستید")
        self.assertEqual((await state.get_data())[PROMPT_MSG_ID], 41)
        self.assertEqual(await state.get_state(), ResellerPlanStates.name.state)

    async def test_prompt_is_sent_new_when_the_bubble_cannot_be_edited(self) -> None:
        bubble, state = _bubble(), _state()
        bubble.edit_text.side_effect = RuntimeError("message is gone")
        bubble.answer.return_value = _bubble(message_id=42)
        await self._ask(bubble, state, edit=True)
        self.assertEqual((await state.get_data())[PROMPT_MSG_ID], 42)

    async def test_owner_new_plan_opens_from_the_menu(self) -> None:
        bubble, state = _bubble(), _state()
        owner = SimpleNamespace(id=1, role=Role.ADMIN.value, telegram_id=777)
        with patch("app.bot.auth.require_bot_owner", new=AsyncMock(return_value=True)):
            await adm_plan_add(SoftCallback(bubble, "adm:plan:add"), state, db_user=owner, session=MagicMock())
        bubble.edit_text.assert_awaited_once()
        self.assertEqual((await state.get_data())[PROMPT_MSG_ID], 41)

    def test_only_taps_count_as_taps(self) -> None:
        self.assertTrue(is_tap(SoftCallback(_bubble(), "x")))
        self.assertFalse(is_tap(_bubble()))


if __name__ == "__main__":
    unittest.main()
