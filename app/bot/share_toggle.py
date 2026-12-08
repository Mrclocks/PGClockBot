"""The «buttons survive a forward» switch on the bot's group-message confirm card (owner and shop).

With it on, the message's screen and plan buttons go out as links that open the bot (``share_links``), so they
stay under the message when someone forwards it to a channel or a group. The card shows the switch only when the
message has buttons; each tap flips the value kept in the flow's state and redraws the preview's buttons, so the
preview always shows what recipients will get.
"""

from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.broadcast_queue import broadcast_keyboard

logger = logging.getLogger(__name__)

SHARE_ON = "🔁 قابل فوروارد: روشن ✅"
SHARE_OFF = "🔁 قابل فوروارد: خاموش"
SHARE_HINT = (
    "«قابل فوروارد» را روشن کنید تا اگر کسی پیام را در کانال یا گروه فوروارد کرد، دکمه‌ها هم بیایند؛ "
    "با لمس، گفتگوی خود او با ربات روی همان بخش باز می‌شود."
)
SHARE_ON_TOAST = "دکمه‌ها لینک ربات می‌شوند و با فوروارد می‌مانند"
SHARE_OFF_TOAST = "دکمه‌ها مثل همیشه زیر پیام ربات باز می‌شوند"


def share_toggle_button(share: bool, callback_data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=SHARE_ON if share else SHARE_OFF, callback_data=callback_data)


def share_toast(share: bool) -> str:
    return SHARE_ON_TOAST if share else SHARE_OFF_TOAST


async def refresh_preview(
    bot: Bot, *, chat_id: int, message_id: int | None, session: AsyncSession, stored: str | None, shop_id: int | None,
    share: bool,
) -> None:
    """Redraw the preview's buttons as the broadcast will send them: links when ``share``, else bot buttons."""
    if not message_id or not stored:
        return
    keyboard = await broadcast_keyboard(session, bot, stored, shop_id=shop_id, share=share)
    try:
        await bot.edit_message_reply_markup(
            chat_id=chat_id, message_id=int(message_id),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard) if keyboard else None,
        )
    except TelegramBadRequest:
        # Deleted by chat cleanup, or already showing these buttons: the confirm card still says what goes out.
        logger.debug("broadcast preview %s not redrawn", message_id, exc_info=True)
