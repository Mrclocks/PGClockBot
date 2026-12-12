"""Open in the main bot a notice the notification bot showed without its buttons (``/start nb_<token>``)."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.notify_bot_handoff import EXPIRED_TEXT, START_PATTERN, START_PREFIX, open_handoff

router = Router(name="notify_bot_open")


@router.message(CommandStart(deep_link=True, magic=F.args.regexp(START_PATTERN)))
async def open_routed_notice(
    message: Message, command: CommandObject, session: AsyncSession, is_reseller_bot: bool = False
) -> None:
    """Send the notice again with its buttons; only the platform bot, and only to one of its recipients."""
    handoff = None
    if not is_reseller_bot and message.from_user is not None:
        token = (command.args or "").removeprefix(START_PREFIX)
        handoff = await open_handoff(session, token, telegram_id=int(message.from_user.id))
    if handoff is None:
        await message.answer(EXPIRED_TEXT)
        return
    await message.answer(handoff.text, parse_mode="HTML", reply_markup=handoff.markup)
