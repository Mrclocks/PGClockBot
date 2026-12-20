"""One-tap answers under a typed prompt (``ask_text(..., quick=...)``).

A tap is fed back as the person's message (``screen_replay.replay_text``), so the prompt's own
handler parses, checks permission and saves it exactly as typed text; no rule is repeated here.
The tapped value comes from the FSM, never from callback data, and only while that prompt is the
one open: a stale button from an earlier prompt does nothing. Callback data: ``qa:<position>``.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from app.bot.nav_input import QUICK_ANSWERS_KEY, QUICK_ROOT
from app.bot.screen_replay import replay_text
from app.services import bot_feedback_texts as feedback

router = Router(name="quick_answers")


async def _tapped_value(callback: CallbackQuery, state: FSMContext) -> str | None:
    """The value of the tapped button when its prompt is still the open one."""
    position = (callback.data or "").removeprefix(f"{QUICK_ROOT}:")
    spec = (await state.get_data()).get(QUICK_ANSWERS_KEY) or {}
    values = spec.get("values") or []
    if not position.isdigit() or int(position) >= len(values) or callback.message is None:
        return None
    if spec.get("prompt") != callback.message.message_id or spec.get("state") != await state.get_state():
        return None
    return str(values[int(position)])


@router.callback_query(F.data.startswith(f"{QUICK_ROOT}:"))
async def quick_answer(callback: CallbackQuery, state: FSMContext) -> None:
    value = await _tapped_value(callback, state)
    if value is None or callback.message is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    await callback.answer()
    if not await replay_text(callback.bot, user=callback.from_user, chat=callback.message.chat, text=value):
        await callback.message.answer(feedback.INVALID)
