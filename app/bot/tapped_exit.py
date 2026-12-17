"""An exit tapped under a message («🏠 منوی اصلی», an added «بازگشت») takes that message with it.

The screen the exit opens is sent as a new message or drawn into another one, so the message the
person tapped would otherwise stay in the chat as a dead copy. The same goes for the prompt of an
input step the exit closed: its «انصراف» no longer belongs to any step. Both are removed once the
screen is up, unless the screen was drawn into that very message or the message is a record the
bot keeps.
"""

from __future__ import annotations

from aiogram import Bot
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app.bot import chat_cleanup
from app.bot.dead_end_guard import was_edited
from app.bot.panel_history import panel_history
from app.services.reminder_messages import forget_reminder


async def step_prompt_id(state: FSMContext | None, chat_id: int) -> int | None:
    """The prompt of the input step open in ``chat_id``, read before the exit closes the step."""
    # Local import: nav_input reaches app.services.delivery, which imports app.bot while it loads.
    from app.bot.nav_input import PROMPT_CHAT_ID, PROMPT_MSG_ID

    if state is None or await state.get_state() is None:
        return None
    data = await state.get_data()
    try:
        prompt_id, prompt_chat = int(data.get(PROMPT_MSG_ID) or 0), int(data.get(PROMPT_CHAT_ID) or 0)
    except (TypeError, ValueError):
        return None
    return prompt_id if prompt_id > 0 and prompt_chat == int(chat_id) else None


async def dismiss_tapped_message(bot: Bot, message: Message, *, prompt_id: int | None = None) -> None:
    """Delete the message an exit was tapped on, and the closed step's prompt (see the module docstring)."""
    key = chat_cleanup.chat_key(message, bot)
    if key is None:
        return
    candidates = {int(message.message_id), *([int(prompt_id)] if prompt_id else [])}
    stale = sorted(mid for mid in candidates if not was_edited(mid) and not chat_cleanup.is_kept(key, mid))
    for message_id in stale:
        panel_history.forget((key[0], key[1], message_id))
        chat_cleanup.forget_id(key, message_id)
        forget_reminder(key, message_id)
    if stale:
        await chat_cleanup.delete_messages(bot, key[1], stale)
