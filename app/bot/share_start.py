"""Open the screen a shared button points at, when someone arrives with ``/start go_…``.

Channel posts and shareable group messages carry link buttons (``share_links``) instead of callback buttons.
Their link opens the person's own chat with the bot; this module opens the named screen there exactly as a tap
in the menu would, through the dispatcher, so every gate and scope check of that screen runs. A plan link
opens only a plan this bot sells now. When the link came from a channel post, the visit is counted for that post
of this bot's tenant only; counting never stops the screen from opening.
"""

from __future__ import annotations

import html
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import Message
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.screen_replay import replay_screen, watching_replay
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services.channel_post_stats import record_visit
from app.services.db_safe import rollback_quiet
from app.services.message_buttons import PLAN_CALLBACK_PREFIX, SCREENS, sellable_plan_ids
from app.services.share_links import ShareTarget

logger = logging.getLogger(__name__)

OPENING_TEXT = "⏳ در حال باز کردن…"
UNAVAILABLE_TEXT = "این بخش الان در دسترس نیست؛ از منوی ربات ادامه دهید."
PLAN_GONE_TEXT = "این پلن دیگر فروخته نمی‌شود؛ پلن‌های فعلی را از «خرید سرویس» ببینید."


async def count_visit(session: AsyncSession, *, shop_id: int | None, target: ShareTarget, person: BotUser) -> None:
    """Count the visit for the post the link came from; a failure is logged and the person carries on."""
    if not target.token:
        return
    try:
        await record_visit(session, shop_id=shop_id, token=target.token, person=person)
    except SQLAlchemyError:
        logger.warning("channel post visit not recorded", exc_info=True)
        await rollback_quiet(session)


async def screen_callback(session: AsyncSession, target: ShareTarget, *, shop_id: int | None) -> str | None:
    """The callback data the target opens, or ``None`` for a plan this bot no longer sells."""
    if target.screen is not None:
        return SCREENS[target.screen][0]
    if target.plan_id is not None and target.plan_id in await sellable_plan_ids(session, shop_id):
        return f"{PLAN_CALLBACK_PREFIX}{int(target.plan_id)}"
    return None


async def open_shared_target(
    message: Message, session: AsyncSession, db_user: BotUser, *, target: ShareTarget, shop_id: int | None
) -> None:
    """Count the visit, then open the target screen in a new panel of the person's chat."""
    bot: Bot | None = message.bot
    if bot is None or message.from_user is None:
        return
    await count_visit(session, shop_id=shop_id, target=target, person=db_user)
    data = await screen_callback(session, target, shop_id=shop_id)
    if data is None:
        await message.answer(PLAN_GONE_TEXT)
        return
    try:
        panel = await message.answer(OPENING_TEXT)
    except TelegramAPIError:
        logger.warning("shared screen panel not sent", exc_info=True)
        return
    with watching_replay() as replay:
        handled = await replay_screen(bot, user=message.from_user, chat_id=panel.chat.id, data=data, message=panel)
    refusal = next((a for a in replay.answers if a.show_alert and a.text), None)
    if handled and refusal is None and replay.was_edited(panel.chat.id, panel.message_id):
        return
    if handled and refusal is None:
        # The screen answered with messages of its own; the placeholder is not needed.
        try:
            await bot.delete_message(chat_id=panel.chat.id, message_id=panel.message_id)
        except TelegramAPIError:
            logger.debug("shared screen placeholder not deleted", exc_info=True)
        return
    await safe_edit_text(panel, html.escape(refusal.text) if refusal else UNAVAILABLE_TEXT)
