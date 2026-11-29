"""Updates from channels where the bot is a member: its promotion or removal, and new posts.

A promotion records the channel for the bot's tenant (active when the promoter is the tenant's staff, otherwise
waiting for approval); a demotion or removal stops using it. A new post in an active channel with automatic
buttons gets them once. A tap on a «tap»-mode button is counted and answered with the bot link it stands for, which
Telegram opens in the person's own chat with the bot. Nothing here replies in the channel. These updates carry no customer, so the customer
middlewares pass them through untouched.
"""

from __future__ import annotations

import html
import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, ChatMemberUpdated, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.channel_access import tenant_of_telegram_user
from app.services import bot_feedback_texts as feedback
from app.services.bot_links import bot_deep_link
from app.services.channel_post_stats import record_tap
from app.services.channel_posts import add_auto_buttons
from app.services.share_links import TAP_PREFIX, parse_tap, share_payload
from app.services.shop_channels import STATUS_ACTIVE, channel_info, record_promotion, rights_from_member

logger = logging.getLogger(__name__)
router = Router(name="channel_events")

CHANNEL_CARD_PREFIX = "chn:v:"


def _tenant_id(is_reseller_bot: bool, reseller_owner_id: int | None) -> int | None:
    return int(reseller_owner_id) if is_reseller_bot and reseller_owner_id else None


async def _tell_promoter(bot: Bot, telegram_id: int, *, title: str, channel_id: int) -> None:
    """Best effort: the staff member who promoted the bot hears the channel is ready, with a way to open it."""
    markup = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="📣 مدیریت کانال", callback_data=f"{CHANNEL_CARD_PREFIX}{channel_id}")]]
    )
    try:
        await bot.send_message(
            telegram_id,
            f"✅ کانال «{html.escape(title or 'بی‌نام')}» به ربات وصل شد.\n"
            "از اینجا می‌توانید پست با دکمه منتشر کنید یا زیر پست‌های کانال دکمه بگذارید.",
            reply_markup=markup,
        )
    except TelegramAPIError:
        logger.info("promoter %s not told about channel %s", telegram_id, channel_id, exc_info=True)


@router.my_chat_member(F.chat.type == ChatType.CHANNEL)
async def on_bot_membership(
    event: ChatMemberUpdated,
    bot: Bot,
    session: AsyncSession,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    rights = rights_from_member(event.new_chat_member)
    promoter = event.from_user.id if event.from_user else None
    staff = await tenant_of_telegram_user(
        session, promoter, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    shop_id = _tenant_id(is_reseller_bot, reseller_owner_id)
    by_staff = staff is not None and staff.shop_id == shop_id
    was_admin = rights_from_member(event.old_chat_member).is_admin
    channel = await record_promotion(
        session, shop_id=shop_id, info=channel_info(event.chat), rights=rights, promoted_by=promoter, by_staff=by_staff
    )
    if channel is not None and by_staff and not was_admin and channel.status == STATUS_ACTIVE and promoter:
        await _tell_promoter(bot, int(promoter), title=channel.title, channel_id=int(channel.id))


@router.channel_post()
async def on_channel_post(
    message: Message,
    bot: Bot,
    session: AsyncSession,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    try:
        await add_auto_buttons(session, bot, shop_id=_tenant_id(is_reseller_bot, reseller_owner_id), message=message)
    except Exception:
        # A background update: log and carry on, so one post never stops the next.
        logger.warning("automatic buttons failed for chat %s", message.chat.id, exc_info=True)


@router.callback_query(F.data.startswith(TAP_PREFIX))
async def on_post_tap(
    callback: CallbackQuery,
    bot: Bot,
    session: AsyncSession,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    """Count the tap, then let Telegram open the button's bot link in the person's own chat."""
    parsed = parse_tap(callback.data)
    tap = None
    if parsed is not None:
        tap = await record_tap(
            session, shop_id=_tenant_id(is_reseller_bot, reseller_owner_id), post_id=parsed[0], index=parsed[1],
            telegram_id=callback.from_user.id,
        )
    if tap is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    me = await bot.me()
    await callback.answer(url=bot_deep_link(me.username, share_payload(tap.button, tap.token)))
