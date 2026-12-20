"""The step before a new channel post goes out: its preview in this chat and the confirmation screen.

The preview shows the post exactly as the channel will: sent by the bot with its buttons on it, or, with «ارسال
با فوروارد», the staff member's own message forwarded with its buttons in a short message underneath (Telegram
does not let a bot add buttons to a forward). The bot's own preview also tells whether this bot may send premium
emoji: when the emoji survive in the preview, forwarding is never needed and is not offered. Forwarding is off by
default; for a text with premium emoji the screen explains both ways and the person chooses.

A new post and a saved draft both end here (``show_confirm``); the flow's values live in the FSM data
(``chn_*`` keys), and the confirmation's options are read back with ``options_from_state``.
"""

from __future__ import annotations

import html
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.channel_access import ChannelTenant
from app.bot.chat_cleanup import chat_key, note_id, release_message
from app.bot.keyboards import _ikb
from app.db.models import ShopChannel
from app.services.broadcast_media import KIND_PHOTO
from app.services.channel_posts import (
    LINK_PREVIEWS,
    PREVIEW_SHOW,
    PostMedia,
    PostOptions,
    buttons_caption,
    buttons_under_forward,
    channel_markup,
    link_preview_options,
)
from app.services.main_menu_button import suppress_main_menu
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)

CB_PUBLISH = "chn:pub"
CB_WHEN = "chn:wh"
CB_FORWARD = "chn:fw"
CB_OPTIONS = "chn:op"
CB_SAVE_DRAFT = "chn:ds"
# The channel card's callback (``channel_hub.CB_CARD``), repeated here so this module does not import the hub.
CARD_PREFIX = "chn:v:"
FORWARD_ON = "↪️ ارسال با فوروارد: روشن ✅"
FORWARD_OFF = "↪️ ارسال با فوروارد: خاموش"
FORWARD_ON_TOAST = "پیام خود شما فوروارد می‌شود؛ ایموجی‌های پریمیوم می‌مانند و دکمه‌ها زیر پست جدا می‌آیند"
FORWARD_OFF_TOAST = "ربات پست را خودش می‌فرستد؛ دکمه‌ها به پست می‌چسبند و ایموجی‌های پریمیوم معمولی می‌شوند"
PREMIUM_EXPLAINED = (
    "⚠️ <b>متن این پست ایموجی پریمیوم دارد</b> و این ربات اجازهٔ فرستادن ایموجی پریمیوم را ندارد. یکی از دو روش را "
    "انتخاب کنید:\n"
    "• <b>ارسال توسط ربات</b> (پیش‌فرض): پست با نام کانال منتشر می‌شود و دکمه‌ها به خود پست می‌چسبند، ولی "
    "ایموجی‌های پریمیوم به ایموجی معمولی تبدیل می‌شوند.\n"
    "• <b>ارسال با فوروارد</b>: همان پیامی که برای ربات فرستادید با برچسب «Forwarded from» و نام شما منتشر می‌شود "
    "و ایموجی‌های پریمیوم می‌مانند. تلگرام اجازه نمی‌دهد به پیام فورواردشده دکمه اضافه شود؛ برای همین دکمه‌ها از "
    "پست جدا می‌شوند و در یک پیام کوتاه جداگانه زیر آن می‌آیند."
)
SOURCE_GONE = "⚠️ پیامی که برای ربات فرستادید پیدا نشد؛ برای فوروارد، پست را دوباره بفرستید."
FORWARD_KEEP_SOURCE = "↪️ پیامی را که برای ربات فرستادید تا انتشار پاک نکنید؛ همان فوروارد می‌شود."
BOT_PREMIUM_OK = "✨ این ربات اجازهٔ ایموجی پریمیوم دارد؛ پست با نام کانال، دکمه‌های چسبیده و همین ایموجی‌ها منتشر می‌شود."
DRAFT_PREMIUM = (
    "⚠️ متن این پیش‌نویس ایموجی پریمیوم دارد و این ربات اجازهٔ فرستادن آن را ندارد؛ ایموجی‌ها در کانال معمولی "
    "می‌شوند. برای نگه داشتن آن‌ها، پست را از «📝 پست جدید» بسازید و «ارسال با فوروارد» را روشن کنید."
)
PREVIEW_NOTE = "پیش‌نمایش بالا همان چیزی است که در کانال دیده می‌شود."
OPTIONS_LABEL = "⚙️ گزینه‌های انتشار"
SAVE_DRAFT_LABEL = "💾 ذخیره به‌عنوان پیش‌نویس"
PREVIEW_NAMES = {"show": "نمایش", "off": "خاموش", "above": "بالای متن"}


class ComposeStates(StatesGroup):
    text = State()
    confirm = State()


def has_premium_emoji(message: Message) -> bool:
    """The text or caption holds a premium (custom) emoji."""
    entities = list(message.entities or []) + list(message.caption_entities or [])
    return any(entity.type == "custom_emoji" for entity in entities)


def options_from_state(data: dict) -> PostOptions:
    """The publishing options chosen in this flow; anything unreadable falls back to the default."""
    preview = data.get("chn_preview")
    return PostOptions(
        silent=data.get("chn_silent") is True,
        protect=data.get("chn_protect") is True,
        link_preview=preview if preview in LINK_PREVIEWS else PREVIEW_SHOW,
    )


def media_from_state(data: dict) -> PostMedia | None:
    raw = data.get("chn_media")
    if not isinstance(raw, dict) or not raw.get("file_id"):
        return None
    return PostMedia(kind=str(raw.get("kind")), file_id=str(raw.get("file_id")))


def forward_source(data: dict) -> tuple[int, int] | None:
    """The staff member's own message to forward, when «ارسال با فوروارد» is on and still offered."""
    source = data.get("chn_source")
    if not offers_forward(data) or not data.get("chn_forward") or not isinstance(source, (list, tuple)) or len(source) != 2:
        return None
    return int(source[0]), int(source[1])


def release_source(message: Message, data: dict) -> None:
    """The staff member's own message is no longer needed for a forward: it leaves with the next screen.

    It is kept only when its premium emoji may need «ارسال با فوروارد»; a forward that went out removes it
    itself (``channel_posts``), so this is for every other way the flow ends.
    """
    source = data.get("chn_source")
    key = chat_key(message)
    if key is None or not isinstance(source, (list, tuple)) or len(source) != 2 or int(source[0]) != key[1]:
        return
    release_message(key, int(source[1]))


def offers_forward(data: dict) -> bool:
    """Forwarding only helps a text with premium emoji this bot cannot send, typed in this chat."""
    return bool(data.get("chn_premium")) and not data.get("chn_bot_premium") and bool(data.get("chn_source"))


def confirm_text(channel: ShopChannel, data: dict) -> str:
    lines = [f"پست بالا همین‌طور در کانال «{html.escape(channel.title or 'بی‌نام')}» منتشر شود؟", PREVIEW_NOTE]
    if data.get("chn_premium") and data.get("chn_bot_premium"):
        lines += ["", BOT_PREMIUM_OK]
    elif offers_forward(data):
        lines += ["", PREMIUM_EXPLAINED]
        if data.get("chn_forward"):
            lines += ["", FORWARD_KEEP_SOURCE]
    elif data.get("chn_premium"):
        lines += ["", DRAFT_PREMIUM]
    chosen = options_summary(options_from_state(data))
    if chosen:
        lines += ["", f"⚙️ {chosen}"]
    return "\n".join(lines)


def options_summary(options: PostOptions) -> str:
    """The options that differ from the default, as one line; empty when none do."""
    parts = []
    if options.silent:
        parts.append("بی‌صدا")
    if options.protect:
        parts.append("بدون فوروارد و ذخیره")
    if options.link_preview != PREVIEW_SHOW:
        parts.append(f"پیش‌نمایش لینک: {PREVIEW_NAMES[options.link_preview]}")
    return " · ".join(parts)


def confirm_markup(ui: dict, channel_id: int, data: dict) -> InlineKeyboardMarkup:
    """«انتشار», «زمان‌بندی», the options, the forward switch when it helps, «پیش‌نویس» and «بازگشت»."""
    rows = [
        [_ikb("✅ انتشار در کانال", callback_data=CB_PUBLISH, ui=ui, style_id="channels", style_fallback="success")],
        [_ikb("⏰ زمان‌بندی", callback_data=CB_WHEN, ui=ui, style_id="channels", style_fallback="secondary")],
        [InlineKeyboardButton(text=OPTIONS_LABEL, callback_data=CB_OPTIONS)],
    ]
    if offers_forward(data):
        rows.append([InlineKeyboardButton(text=FORWARD_ON if data.get("chn_forward") else FORWARD_OFF, callback_data=CB_FORWARD)])
    rows.append([InlineKeyboardButton(text=SAVE_DRAFT_LABEL, callback_data=CB_SAVE_DRAFT)])
    rows.append([kb.back_button(ui, f"{CARD_PREFIX}{channel_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _kept_premium(sent: Message | None) -> bool:
    if not isinstance(sent, Message):
        return False
    entities = list(sent.entities or []) + list(sent.caption_entities or [])
    return any(entity.type == "custom_emoji" for entity in entities)


async def _bot_preview(message: Message, data: dict, markup: InlineKeyboardMarkup | None) -> bool:
    """The post as the bot sends it; True when its premium emoji came back intact (the bot may send them).

    The channel gets only the post's own buttons, so the preview carries no «🏠 منوی اصلی» either.
    """
    body, media, options = str(data.get("chn_text") or ""), media_from_state(data), options_from_state(data)
    extra: dict[str, object] = {"reply_markup": markup, "parse_mode": "HTML"}
    with suppress_main_menu():
        if media is None:
            preview = link_preview_options(options)
            sent = await message.answer(body, **extra, **({"link_preview_options": preview} if preview else {}))
        elif media.kind == KIND_PHOTO:
            sent = await message.answer_photo(media.file_id, caption=body or None, **extra)
        else:
            sent = await message.answer_video(media.file_id, caption=body or None, **extra)
    return _kept_premium(sent)


async def _forward_preview(
    message: Message, bot: Bot, channel: ShopChannel, source: tuple[int, int], markup: InlineKeyboardMarkup | None
) -> None:
    """The staff member's message forwarded here, with its buttons where the channel will show them."""
    chat_id = int(message.chat.id)
    try:
        forwarded = await bot.forward_message(chat_id, from_chat_id=source[0], message_id=source[1])
    except TelegramAPIError:
        logger.info("channel post preview: source message %s not forwarded", source[1], exc_info=True)
        await message.answer(SOURCE_GONE)
        return
    key = chat_key(message)
    if key is not None:
        # A forward is not one of the sends the screen rules track; the preview is temporary like the rest.
        note_id(key, int(forwarded.message_id))
    if markup is not None:
        with suppress_main_menu():
            await buttons_under_forward(bot, chat_id, int(forwarded.message_id), markup, caption=buttons_caption(channel))


async def send_preview(
    message: Message, bot: Bot, session: AsyncSession, tenant: ChannelTenant, channel: ShopChannel, state: FSMContext
) -> None:
    """Show the post as the channel will; the bot's own preview records whether this bot keeps premium emoji."""
    data = await state.get_data()
    markup = await channel_markup(session, bot, shop_id=tenant.shop_id, buttons=data.get("chn_buttons"), token=None)
    source = forward_source(data)
    if source is not None:
        await _forward_preview(message, bot, channel, source, markup)
        return
    kept = await _bot_preview(message, data, markup)
    if data.get("chn_premium") and kept:
        await state.update_data(chn_bot_premium=True, chn_forward=False)
        # This bot sends premium emoji itself, so forwarding is never offered and the typed message can go.
        release_source(message, data)


async def show_confirm(
    message: Message, bot: Bot, session: AsyncSession, tenant: ChannelTenant, channel: ShopChannel, state: FSMContext
) -> None:
    """The preview, then the confirmation screen; the flow waits in ``ComposeStates.confirm``."""
    await send_preview(message, bot, session, tenant, channel, state)
    await state.set_state(ComposeStates.confirm)
    data = await state.get_data()
    ui = await get_all_settings(session, reseller_id=tenant.shop_id)
    await message.answer(confirm_text(channel, data), reply_markup=confirm_markup(ui, int(channel.id), data))
