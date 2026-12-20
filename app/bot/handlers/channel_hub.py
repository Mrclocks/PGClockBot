"""Staff screens for the bot's channels: the list, one channel's card, connecting a channel, checking the bot's
rights again, removing a channel, and the recent posts with what they brought.

Every screen resolves the tenant again from the bot and the person (``channel_access``) and reads channels and
posts only within it; an id in callback data that is not this tenant's reads as missing. Connecting uses
Telegram's own channel picker, which also promotes the bot with the rights it needs; a forwarded post or an
``@username`` works as well. The bot's and the person's admin status are read from Telegram before a channel is
connected.
"""

from __future__ import annotations

import html
import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    ChatAdministratorRights,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    KeyboardButtonRequestChat,
    Message,
    ReplyKeyboardMarkup,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.channel_access import ChannelTenant, channel_tenant
from app.bot.channel_post_confirm import release_source
from app.bot.keyboards import _ikb, _label_or
from app.bot.menu_nav import build_main_reply_keyboard
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, ChannelPost, ShopChannel
from app.services import bot_feedback_texts as feedback
from app.services.channel_post_stats import EMPTY_STATS, PostStats, forget_post, list_posts, post_stats
from app.services.broadcast_schedule import schedule_label
from app.services.channel_post_schedule import cancel_scheduled
from app.services.channel_post_actions import can_edit_text, is_own_post
from app.services.channel_posts import (
    FORWARD_BUTTONS_TEXT,
    KIND_LABELS,
    KIND_PUBLISHED,
    STATUS_DELETED,
    STATUS_LABELS as POST_STATUS_LABELS,
    STATUS_SCHEDULED,
    effective_status,
    get_post,
)
from app.services.message_buttons import shop_key, stored_inputs
from app.services.shop_channels import (
    NOT_ADMIN,
    PERSON_NOT_ADMIN,
    STATUS_ACTIVE,
    STATUS_LABELS,
    STATUS_PENDING,
    TOO_MANY,
    MODE_HINTS,
    MODE_LABELS,
    ChannelInfo,
    apply_rights,
    channel_info,
    get_channel,
    is_channel_admin,
    list_channels,
    post_link,
    read_bot_rights,
    record_promotion,
    remove_channel,
    set_button_mode,
)
from app.services.share_links import MODE_LINK, MODE_TAP
from app.services.button_styles import style_or_none
from app.services.rich_text import button_icon_custom_emoji_id
from app.services.users import DEFAULT_SETTINGS, get_all_settings

logger = logging.getLogger(__name__)
router = Router(name="channel_hub")

CB_HUB = "chn:h"
CB_ADD = "chn:add"
CB_CARD = "chn:v:"
CB_RECHECK = "chn:rc:"
CB_REMOVE = "chn:rm:"
CB_REMOVE_YES = "chn:rmy:"
CB_POSTS = "chn:ps"
CB_POST = "chn:p:"
CB_FORGET = "chn:pf:"
CB_MODE = "chn:md:"
CB_POST_CANCEL = "chn:pc:"
# Opened by channel_compose; named here so the cards can link to them.
CB_NEW_POST = "chn:np:"
CB_ATTACH = "chn:at:"
CB_AUTO = "chn:au:"
CB_POST_EDIT = "chn:pe:"
CB_POST_CLEAR = "chn:px:"
# Opened by channel_post_manage and channel_draft_screens.
CB_POST_TEXT = "chn:pt:"
CB_POST_DELETE = "chn:pd:"
CB_POST_PIN = "chn:pp:"
CB_POST_UNPIN = "chn:pu:"
CB_POST_TIMER = "chn:pa:"
CB_DRAFTS = "chn:dl:"
CB_CAPTION = "chn:bc:"
PLATFORM_BACK = "nv:adm:broadcast"
SHOP_BACK = "shp:bc:hub"
PICK_REQUEST_ID = 4201
PICK_LABEL_KEY = "btn_channel_pick"
CANCEL_LABEL_KEY = "btn_channel_cancel"
ADD_LABEL_KEY = "btn_channel_add"
POSTS_SHOWN = 8
STATUS_ICONS = {STATUS_ACTIVE: "🟢", STATUS_PENDING: "🟡"}
HUB_TEXT = (
    "📣 <b>کانال‌ها</b>\n\n"
    "ربات را ادمین کانال کنید تا پست با دکمه منتشر کند، زیر پست‌های کانال دکمه بگذارد یا زیر هر پست تازه "
    "خودکار دکمه بیاورد. دکمه‌ها لینک‌اند: با لمس، گفتگوی خود مشتری با ربات باز می‌شود و با فوروارد هم می‌مانند."
)
ADD_TEXT = (
    "📣 <b>افزودن کانال</b>\n\n"
    "دکمهٔ «انتخاب کانال» را بزنید و کانالی را که ادمینش هستید انتخاب کنید؛ تلگرام ربات را با دسترسی ارسال و "
    "ویرایش پیام ادمین همان کانال می‌کند.\n\n"
    "اگر ربات را قبلاً ادمین کرده‌اید، یک پست از کانال را اینجا فوروارد کنید یا یوزرنیم کانال (مثل @mychannel) را بفرستید."
)
NOT_A_CHANNEL = "این گفتگو کانال نیست؛ یک کانال انتخاب کنید."
CHANNEL_UNREADABLE = "کانال پیدا نشد؛ یوزرنیم را درست بفرستید یا از دکمهٔ «انتخاب کانال» استفاده کنید."
TELEGRAM_BUSY = "پاسخ تلگرام نرسید؛ چند لحظه بعد دوباره امتحان کنید."
ADD_HINT = "از دکمهٔ «انتخاب کانال» استفاده کنید، یک پست کانال را فوروارد کنید یا یوزرنیم کانال را بفرستید."


class ChannelAddStates(StatesGroup):
    picking = State()


def parse_id(data: str | None, prefix: str) -> int | None:
    """A positive id after ``prefix`` in callback data, or ``None``."""
    raw = (data or "")[len(prefix):]
    if not raw.isdigit() or len(raw) > 12:
        return None
    value = int(raw)
    return value if value > 0 else None


async def tenant_for(
    session: AsyncSession, db_user: BotUser | None, *, is_reseller_bot: bool = False, reseller_owner_id: int | None = None
) -> ChannelTenant | None:
    return await channel_tenant(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)


async def tenant_or_alert(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, **kw: object) -> ChannelTenant | None:
    tenant = await tenant_for(
        session, db_user, is_reseller_bot=bool(kw.get("is_reseller_bot")), reseller_owner_id=kw.get("reseller_owner_id")
    )
    if tenant is None:
        await callback.answer(feedback.ACTION_NOT_ALLOWED, show_alert=True)
    return tenant


def _button(text: str, callback_data: str, ui: dict, *, tone: str = "primary") -> InlineKeyboardButton:
    return _ikb(text, callback_data=callback_data, ui=ui, style_id="channels", style_fallback=tone)


def _title(channel: ShopChannel) -> str:
    return html.escape(channel.title or "کانال بی‌نام")


def hub_markup(channels: list[ShopChannel], ui: dict, *, shop_id: int | None) -> InlineKeyboardMarkup:
    rows = [
        [_button(f"{STATUS_ICONS.get(c.status, '🔴')} {c.title or 'کانال بی‌نام'}", f"{CB_CARD}{c.id}", ui, tone="secondary")]
        for c in channels
    ]
    rows.append([_ikb(_label_or(ui, ADD_LABEL_KEY, "➕ افزودن کانال"), callback_data=CB_ADD, ui=ui,
                      label_key=ADD_LABEL_KEY, style_id="channel_add")])
    if channels:
        rows.append([_button("📜 پست‌های اخیر", CB_POSTS, ui, tone="secondary")])
    rows.append([kb.back_button(ui, PLATFORM_BACK if shop_id is None else SHOP_BACK)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def show_hub(message: Message, session: AsyncSession, tenant: ChannelTenant, *, edit: bool) -> None:
    channels = await list_channels(session, tenant.shop_id)
    ui = await get_all_settings(session, reseller_id=tenant.shop_id)
    text = HUB_TEXT if channels else f"{HUB_TEXT}\n\nهنوز کانالی وصل نشده است."
    markup = hub_markup(channels, ui, shop_id=tenant.shop_id)
    if edit:
        await safe_edit_text(message, text, reply_markup=markup)
    else:
        await message.answer(text, reply_markup=markup)


def _rights_line(channel: ShopChannel) -> str:
    def mark(flag: bool) -> str:
        return "✅" if flag else "❌"

    return f"دسترسی ربات: ارسال {mark(channel.can_post)} · ویرایش {mark(channel.can_edit)}"


def card_text(channel: ShopChannel) -> str:
    lines = [f"📣 <b>{_title(channel)}</b>"]
    if channel.username:
        lines.append(f'<a href="https://t.me/{html.escape(channel.username)}">@{html.escape(channel.username)}</a>')
    lines += ["", f"وضعیت: {STATUS_LABELS.get(channel.status, channel.status)}", _rights_line(channel)]
    auto = len(stored_inputs(channel.auto_buttons)) if channel.auto_enabled else 0
    lines.append(f"دکمهٔ خودکار زیر پست‌های تازه: {'روشن · ' + str(auto) + ' دکمه' if auto else 'خاموش'}")
    lines.append(f"حالت دکمه‌ها: {MODE_LABELS.get(channel.button_mode, channel.button_mode)}")
    lines.append(f"<i>{MODE_HINTS.get(channel.button_mode, '')}</i>")
    caption = html.escape(channel.buttons_caption or FORWARD_BUTTONS_TEXT)
    lines.append(f"متن پیام دکمه‌های پست فورواردی: «{caption}»")
    if channel.status == STATUS_PENDING:
        lines += ["", "ربات را کس دیگری ادمین این کانال کرده است؛ اگر کانال مال شماست «تأیید کانال» را بزنید."]
    return "\n".join(lines)


def card_markup(channel: ShopChannel, ui: dict, *, link: str | None = None) -> InlineKeyboardMarkup:
    """The card's actions; ``link`` opens a post just published, above them."""
    rows: list[list[InlineKeyboardButton]] = [[InlineKeyboardButton(text="🔗 مشاهدهٔ پست", url=link)]] if link else []
    if channel.status == STATUS_ACTIVE:
        rows.append([
            _button("📝 پست جدید", f"{CB_NEW_POST}{channel.id}", ui),
            _button("🗂 پیش‌نویس‌ها", f"{CB_DRAFTS}{channel.id}", ui, tone="secondary"),
        ])
        rows.append([
            _button("🔘 دکمه روی پست موجود", f"{CB_ATTACH}{channel.id}", ui, tone="secondary"),
            _button("⚙️ دکمهٔ خودکار", f"{CB_AUTO}{channel.id}", ui, tone="secondary"),
        ])
        other = MODE_TAP if channel.button_mode != MODE_TAP else MODE_LINK
        rows.append([_button(f"🔁 تغییر به «{MODE_LABELS[other]}»", f"{CB_MODE}{channel.id}", ui, tone="secondary")])
        rows.append([_button("💬 متن پیام دکمه‌های فوروارد", f"{CB_CAPTION}{channel.id}", ui, tone="secondary")])
        rows.append([_button("🔄 بررسی دسترسی ربات", f"{CB_RECHECK}{channel.id}", ui, tone="secondary")])
    else:
        label = "✅ تأیید کانال" if channel.status == STATUS_PENDING else "🔄 بررسی دوباره"
        rows.append([_button(label, f"{CB_RECHECK}{channel.id}", ui)])
    rows.append([_button("🗑 حذف کانال", f"{CB_REMOVE}{channel.id}", ui, tone="danger")])
    rows.append([kb.back_button(ui, CB_HUB)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def show_card(
    message: Message, session: AsyncSession, tenant: ChannelTenant, channel: ShopChannel, *, edit: bool,
    notice: str | None = None, link: str | None = None,
) -> None:
    """The channel's card; ``notice`` is the outcome of the step that led here (a post just published)."""
    ui = await get_all_settings(session, reseller_id=tenant.shop_id)
    text, markup = card_text(channel), card_markup(channel, ui, link=link)
    if notice:
        text = f"{notice}\n\n{text}"
    if edit:
        await safe_edit_text(message, text, reply_markup=markup, disable_web_page_preview=True)
    else:
        await message.answer(text, reply_markup=markup, disable_web_page_preview=True)


async def open_card(message: Message, session: AsyncSession, tenant: ChannelTenant, channel_id: int, *, edit: bool) -> bool:
    channel = await get_channel(session, tenant.shop_id, channel_id)
    if channel is None:
        return False
    await show_card(message, session, tenant, channel, edit=edit)
    return True


async def _leave_flow(callback: CallbackQuery, state: FSMContext) -> None:
    """«بازگشت» out of a post's flow: its typed post, kept for a possible forward, goes with the next screen."""
    if isinstance(callback.message, Message):
        release_source(callback.message, await state.get_data())
    await state.clear()


@router.callback_query(F.data == CB_HUB)
async def cb_hub(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    if tenant is None:
        return
    await _leave_flow(callback, state)
    await callback.answer()
    if isinstance(callback.message, Message):
        await show_hub(callback.message, session, tenant, edit=True)


@router.callback_query(F.data.startswith(CB_CARD))
async def cb_card(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    channel_id = parse_id(callback.data, CB_CARD)
    if tenant is None:
        return
    await _leave_flow(callback, state)
    if channel_id is None or not isinstance(callback.message, Message):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    if not await open_card(callback.message, session, tenant, channel_id, edit=True):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    await callback.answer()


def reply_button(ui: dict | None, label_key: str, style_id: str, **extra: object) -> KeyboardButton:
    """A bottom-keyboard button with the label, premium emoji and colour staff set for it (or the defaults)."""
    raw = (ui or {}).get(label_key) or DEFAULT_SETTINGS.get(label_key) or ""
    options: dict[str, object] = {**extra}
    icon = button_icon_custom_emoji_id(raw)
    if icon:
        options["icon_custom_emoji_id"] = icon
    style = style_or_none(ui, style_id)
    if style:
        options["style"] = style
    return KeyboardButton(text=_label_or(ui, label_key, label_key), **options)


def is_pick_cancel(ui: dict | None, text: str) -> bool:
    """The picker's «انصراف» as it is labelled now, or any of the bot's usual cancel words."""
    return text == _label_or(ui, CANCEL_LABEL_KEY, "") or kb.is_cancel_text(text)


def pick_keyboard(ui: dict | None = None) -> ReplyKeyboardMarkup:
    """Telegram's channel picker, asking it to make the bot an admin that may post and edit."""
    rights = ChatAdministratorRights(
        is_anonymous=False, can_manage_chat=False, can_delete_messages=False, can_manage_video_chats=False,
        can_restrict_members=False, can_promote_members=False, can_change_info=False, can_invite_users=False,
        can_post_stories=False, can_edit_stories=False, can_delete_stories=False, can_send_welcome_messages=False,
        can_post_messages=True, can_edit_messages=True,
    )
    request = KeyboardButtonRequestChat(
        request_id=PICK_REQUEST_ID, chat_is_channel=True, bot_administrator_rights=rights,
        user_administrator_rights=rights, request_title=True, request_username=True,
    )
    return ReplyKeyboardMarkup(
        keyboard=[
            [reply_button(ui, PICK_LABEL_KEY, "channel_pick", request_chat=request)],
            [reply_button(ui, CANCEL_LABEL_KEY, "channel_cancel")],
        ],
        resize_keyboard=True, one_time_keyboard=True,
    )


@router.callback_query(F.data == CB_ADD)
async def cb_add(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    if tenant is None:
        return
    await callback.answer()
    await state.set_state(ChannelAddStates.picking)
    await state.update_data(chn_shop=shop_key(tenant.shop_id))
    if isinstance(callback.message, Message):
        ui = await get_all_settings(session, reseller_id=tenant.shop_id)
        await callback.message.answer(ADD_TEXT, reply_markup=pick_keyboard(ui))


async def _back_to_menu(message: Message, session: AsyncSession, db_user: BotUser, text: str, **kw: object) -> None:
    """The picker keyboard goes and the person's own main menu comes back."""
    main_kb, _ui, _role = await build_main_reply_keyboard(
        session, db_user, is_reseller_bot=bool(kw.get("is_reseller_bot")), reseller_owner_id=kw.get("reseller_owner_id")
    )
    await message.answer(text, reply_markup=main_kb)


async def _picked_tenant(message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object):
    """The tenant of a picker answer, when the person may still manage channels and started the picker here."""
    tenant = await tenant_for(
        session, db_user, is_reseller_bot=bool(kw.get("is_reseller_bot")), reseller_owner_id=kw.get("reseller_owner_id")
    )
    data = await state.get_data()
    if tenant is None or data.get("chn_shop") != shop_key(tenant.shop_id):
        await state.clear()
        await _back_to_menu(message, session, db_user, feedback.ACTION_NOT_ALLOWED_REPLY, **kw)
        return None
    return tenant


async def _connect(
    message: Message, bot: Bot, session: AsyncSession, db_user: BotUser, state: FSMContext, tenant: ChannelTenant,
    info: ChannelInfo, **kw: object,
) -> None:
    """Connect the channel after Telegram confirms the bot and this person are both its admins."""
    person = message.from_user
    try:
        rights = await read_bot_rights(bot, info.chat_id)
        person_is_admin = person is not None and await is_channel_admin(bot, info.chat_id, person.id)
    except TelegramAPIError:
        logger.warning("channel %s rights not read", info.chat_id, exc_info=True)
        await message.answer(TELEGRAM_BUSY)
        return
    if not rights.is_admin:
        await message.answer(f"⚠️ {NOT_ADMIN}")
        return
    if not person_is_admin:
        await state.clear()
        await _back_to_menu(message, session, db_user, f"⚠️ {PERSON_NOT_ADMIN}", **kw)
        return
    channel = await record_promotion(
        session, shop_id=tenant.shop_id, info=info, rights=rights, promoted_by=person.id, by_staff=True
    )
    await state.clear()
    if channel is None:
        await _back_to_menu(message, session, db_user, f"⚠️ {TOO_MANY}", **kw)
        return
    await _back_to_menu(message, session, db_user, f"✅ کانال «{_title(channel)}» وصل شد.", **kw)
    await show_card(message, session, tenant, channel, edit=False)


@router.message(ChannelAddStates.picking, F.chat_shared)
async def on_chat_shared(message: Message, bot: Bot, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant = await _picked_tenant(message, session, db_user, state, **kw)
    shared = message.chat_shared
    if tenant is None or shared is None or shared.request_id != PICK_REQUEST_ID:
        return
    info = ChannelInfo(int(shared.chat_id), str(shared.title or "")[:128], (shared.username or None))
    await _connect(message, bot, session, db_user, state, tenant, info, **kw)


@router.message(ChannelAddStates.picking, F.forward_origin)
async def on_forwarded(message: Message, bot: Bot, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant = await _picked_tenant(message, session, db_user, state, **kw)
    if tenant is None:
        return
    chat = getattr(message.forward_origin, "chat", None)
    if chat is None or chat.type != ChatType.CHANNEL:
        await message.answer(NOT_A_CHANNEL)
        return
    await _connect(message, bot, session, db_user, state, tenant, channel_info(chat), **kw)


@router.message(ChannelAddStates.picking)
async def on_pick_text(message: Message, bot: Bot, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant = await _picked_tenant(message, session, db_user, state, **kw)
    if tenant is None:
        return
    text = (message.text or "").strip()
    if is_pick_cancel(await get_all_settings(session, reseller_id=tenant.shop_id), text):
        await state.clear()
        await _back_to_menu(message, session, db_user, feedback.CANCELLED, **kw)
        await show_hub(message, session, tenant, edit=False)
        return
    username = text.removeprefix("https://t.me/").removeprefix("t.me/").lstrip("@")
    if not username or not username.replace("_", "").isalnum() or not 5 <= len(username) <= 32:
        await message.answer(ADD_HINT)
        return
    try:
        chat = await bot.get_chat(f"@{username}")
    except TelegramBadRequest:
        await message.answer(CHANNEL_UNREADABLE)
        return
    except TelegramAPIError:
        logger.warning("channel @%s not read", username, exc_info=True)
        await message.answer(TELEGRAM_BUSY)
        return
    if chat.type != ChatType.CHANNEL:
        await message.answer(NOT_A_CHANNEL)
        return
    await _connect(message, bot, session, db_user, state, tenant, channel_info(chat), **kw)


@router.callback_query(F.data.startswith(CB_RECHECK))
async def cb_recheck(callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    """Read the bot's rights again; staff asking here also approves a channel waiting for approval."""
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    channel_id = parse_id(callback.data, CB_RECHECK)
    if tenant is None:
        return
    channel = await get_channel(session, tenant.shop_id, channel_id) if channel_id else None
    if channel is None or not isinstance(callback.message, Message):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    chat_id = int(channel.chat_id)
    await session.commit()
    try:
        rights = await read_bot_rights(bot, chat_id)
        chat = await bot.get_chat(chat_id) if rights.is_admin else None
    except TelegramAPIError:
        logger.warning("channel %s rights not read", chat_id, exc_info=True)
        await callback.answer(TELEGRAM_BUSY, show_alert=True)
        return
    try:
        channel = await apply_rights(session, channel, rights, approve=True, info=channel_info(chat) if chat else None)
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        await show_card(callback.message, session, tenant, channel, edit=True)
        return
    await callback.answer("دسترسی ربات به‌روز شد")
    await show_card(callback.message, session, tenant, channel, edit=True)


@router.callback_query(F.data.startswith(CB_MODE))
async def cb_mode(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    """Switch the channel between «قابل فوروارد» and «آمار دقیق لمس»; posts already sent keep their buttons."""
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    channel_id = parse_id(callback.data, CB_MODE)
    if tenant is None:
        return
    channel = await get_channel(session, tenant.shop_id, channel_id) if channel_id else None
    if channel is None or not isinstance(callback.message, Message):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    mode = MODE_TAP if channel.button_mode != MODE_TAP else MODE_LINK
    await set_button_mode(session, tenant.shop_id, int(channel.id), mode)
    await session.refresh(channel)
    await callback.answer(f"از این به بعد: {MODE_LABELS[mode]}")
    await show_card(callback.message, session, tenant, channel, edit=True)


@router.callback_query(F.data.startswith(CB_REMOVE_YES))
async def cb_remove_yes(callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    channel_id = parse_id(callback.data, CB_REMOVE_YES)
    if tenant is None:
        return
    chat_id = await remove_channel(session, tenant.shop_id, channel_id) if channel_id else None
    if chat_id is None or not isinstance(callback.message, Message):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    try:
        await bot.leave_chat(chat_id)
    except TelegramAPIError:
        logger.info("bot did not leave channel %s", chat_id, exc_info=True)
    await callback.answer("کانال حذف شد")
    await show_hub(callback.message, session, tenant, edit=True)


@router.callback_query(F.data.startswith(CB_REMOVE))
async def cb_remove(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    channel_id = parse_id(callback.data, CB_REMOVE)
    if tenant is None:
        return
    channel = await get_channel(session, tenant.shop_id, channel_id) if channel_id else None
    if channel is None or not isinstance(callback.message, Message):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    await callback.answer()
    ui = await get_all_settings(session, reseller_id=tenant.shop_id)
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [_button("🗑 بله، حذف شود", f"{CB_REMOVE_YES}{channel.id}", ui, tone="danger")],
        [kb.back_button(ui, f"{CB_CARD}{channel.id}")],
    ])
    await safe_edit_text(
        callback.message,
        f"کانال «{_title(channel)}» حذف شود؟\n\nربات از کانال خارج می‌شود و تاریخچهٔ پست‌هایش پاک می‌شود. "
        "پست‌ها و دکمه‌هایی که در کانال هستند همان‌جا می‌مانند.",
        reply_markup=markup,
    )


def post_action_rows(post: ChannelPost, ui: dict) -> list[list[InlineKeyboardButton]]:
    """What staff can do with a post in an active channel: its buttons, its text, pinning and removal."""
    rows: list[list[InlineKeyboardButton]] = []
    in_channel = bool(post.message_id) and post.status != STATUS_DELETED
    if in_channel:
        rows.append([_button("✏️ تغییر دکمه‌ها", f"{CB_POST_EDIT}{post.id}", ui)])
        if post.buttons:
            rows.append([_button("🧹 حذف دکمه‌ها از پست", f"{CB_POST_CLEAR}{post.id}", ui, tone="danger")])
    if can_edit_text(post):
        rows.append([_button("📝 ویرایش متن پست", f"{CB_POST_TEXT}{post.id}", ui, tone="secondary")])
    if in_channel:
        pin = ("📍 برداشتن سنجاق", CB_POST_UNPIN) if post.pinned else ("📌 سنجاق در کانال", CB_POST_PIN)
        rows.append([_button(pin[0], f"{pin[1]}{post.id}", ui, tone="secondary")])
    if is_own_post(post) or (post.status == STATUS_SCHEDULED and post.kind == KIND_PUBLISHED):
        rows.append([_button("⏳ حذف خودکار", f"{CB_POST_TIMER}{post.id}", ui, tone="secondary")])
    if is_own_post(post):
        rows.append([_button("🗑 حذف از کانال", f"{CB_POST_DELETE}{post.id}", ui, tone="danger")])
    return rows


def _stats_line(numbers: PostStats) -> str:
    taps = f"👆 {numbers.taps} لمس · " if numbers.taps else ""
    return f"{taps}👥 {numbers.visitors} ورود · 🆕 {numbers.new_people} تازه · 🛒 {numbers.buyers} خریدار"


def _post_line(post: ChannelPost, titles: dict[int, str], numbers: PostStats) -> str:
    status = POST_STATUS_LABELS.get(effective_status(post), post.status)
    return f"#{post.id} · {html.escape(titles.get(int(post.channel_id), ''))} · {status}\n{_stats_line(numbers)}"


async def show_posts(message: Message, session: AsyncSession, tenant: ChannelTenant) -> None:
    rows = await list_posts(session, tenant.shop_id, limit=POSTS_SHOWN)
    titles = {int(c.id): c.title for c in await list_channels(session, tenant.shop_id)}
    counts = await post_stats(session, tenant.shop_id, [int(p.id) for p in rows])
    ui = await get_all_settings(session, reseller_id=tenant.shop_id)
    lines = [_post_line(p, titles, counts.get(int(p.id), EMPTY_STATS)) for p in rows]
    text = "📜 <b>پست‌های اخیر</b>\n\n" + ("\n\n".join(lines) if lines else "هنوز پستی با دکمه ثبت نشده است.")
    buttons = [_button(f"#{p.id}", f"{CB_POST}{p.id}", ui, tone="secondary") for p in rows]
    markup = [buttons[i:i + 4] for i in range(0, len(buttons), 4)]
    markup.append([kb.back_button(ui, CB_HUB)])
    await safe_edit_text(message, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=markup))


@router.callback_query(F.data == CB_POSTS)
async def cb_posts(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    if tenant is None or not isinstance(callback.message, Message):
        return
    await callback.answer()
    await show_posts(callback.message, session, tenant)


async def show_post(
    message: Message, session: AsyncSession, tenant: ChannelTenant, post: ChannelPost, *, edit: bool = True
) -> None:
    channel = await get_channel(session, tenant.shop_id, int(post.channel_id))
    numbers = (await post_stats(session, tenant.shop_id, [int(post.id)])).get(int(post.id), EMPTY_STATS)
    ui = await get_all_settings(session, reseller_id=tenant.shop_id)
    status = POST_STATUS_LABELS.get(effective_status(post), post.status)
    snippet = html.escape((post.text or "")[:200])
    lines = [
        f"📝 <b>پست #{post.id}</b> · {KIND_LABELS.get(post.kind, post.kind)}",
        f"کانال: {_title(channel) if channel else '—'}",
        f"وضعیت: {status}" + (f" · {schedule_label(post.send_after)}" if post.status == STATUS_SCHEDULED and post.send_after else ""),
        f"دکمه‌ها: {len(stored_inputs(post.buttons))}",
        _stats_line(numbers) + f" · {numbers.orders} سفارش",
    ]
    if post.pinned:
        lines.append("📌 سنجاق شده")
    if post.delete_after:
        lines.append(f"⏳ حذف خودکار: {schedule_label(post.delete_after)}")
    if snippet:
        lines += ["", f"<blockquote>{snippet}</blockquote>"]
    rows: list[list[InlineKeyboardButton]] = []
    link = post_link(channel, post.message_id) if channel and post.status != STATUS_DELETED else None
    if link:
        rows.append([InlineKeyboardButton(text="🔗 مشاهدهٔ پست", url=link)])
    if channel is not None and channel.status == STATUS_ACTIVE:
        rows += post_action_rows(post, ui)
    if post.status == STATUS_SCHEDULED:
        rows.append([_button("⏹ لغو انتشار", f"{CB_POST_CANCEL}{post.id}", ui, tone="danger")])
    rows.append([_button("🗑 حذف از تاریخچه", f"{CB_FORGET}{post.id}", ui, tone="danger")])
    rows.append([kb.back_button(ui, CB_POSTS)])
    markup = InlineKeyboardMarkup(inline_keyboard=rows)
    if edit:
        await safe_edit_text(message, "\n".join(lines), reply_markup=markup)
    else:
        await message.answer("\n".join(lines), reply_markup=markup)


@router.callback_query(F.data.startswith(CB_POST))
async def cb_post(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    post_id = parse_id(callback.data, CB_POST)
    if tenant is None:
        return
    post = await get_post(session, tenant.shop_id, post_id) if post_id else None
    if post is None or not isinstance(callback.message, Message):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    await callback.answer()
    await show_post(callback.message, session, tenant, post)


@router.callback_query(F.data.startswith(CB_FORGET))
async def cb_forget(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    post_id = parse_id(callback.data, CB_FORGET)
    if tenant is None:
        return
    if not post_id or not await forget_post(session, tenant.shop_id, post_id):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    await callback.answer("از تاریخچه حذف شد؛ پست در کانال می‌ماند")
    if isinstance(callback.message, Message):
        await show_posts(callback.message, session, tenant)


@router.callback_query(F.data.startswith(CB_POST_CANCEL))
async def cb_post_cancel(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    """Cancel a scheduled post before it goes out."""
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    post_id = parse_id(callback.data, CB_POST_CANCEL)
    if tenant is None:
        return
    if not post_id or not await cancel_scheduled(session, tenant.shop_id, post_id):
        await callback.answer("این پست دیگر در صف نیست", show_alert=True)
        return
    await callback.answer("انتشار لغو شد")
    post = await get_post(session, tenant.shop_id, post_id)
    if post is not None and isinstance(callback.message, Message):
        await show_post(callback.message, session, tenant, post)
