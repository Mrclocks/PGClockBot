"""Staff actions on one post already in the channel, from its card in «📜 پست‌های اخیر»: change its text, pin or
unpin it, remove it now (after a confirmation) or at a chosen time. Also the channel's own setting for the text
of the short message that carries a forwarded post's buttons.

The rules (which posts can be edited or removed, idempotent claims, Telegram's refusals) live in
``channel_post_actions``; these handlers resolve the tenant again on every step and show a safe reason when
something was not done.
"""

from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.broadcast_media_input import source_html
from app.bot.channel_access import ChannelTenant
from app.bot.handlers.channel_compose import CANCEL_CODE, flow_data, flow_tenant
from app.bot.handlers.channel_hub import (
    CB_CAPTION,
    CB_CARD,
    CB_POST,
    CB_POST_DELETE,
    CB_POST_PIN,
    CB_POST_TEXT,
    CB_POST_TIMER,
    CB_POST_UNPIN,
    open_card,
    parse_id,
    show_post,
    tenant_or_alert,
)
from app.bot.keyboards import _ikb
from app.bot.nav_input import ask_text
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, ChannelPost
from app.services import bot_feedback_texts as feedback
from app.services.channel_post_actions import (
    can_edit_text,
    delete_post,
    edit_post_text,
    set_delete_after,
    set_pinned,
)
from app.services.channel_posts import get_post
from app.services.redact import user_safe_error
from app.services.shop_channels import BUTTONS_CAPTION_MAX, get_channel, set_buttons_caption
from app.services.users import get_all_settings

router = Router(name="channel_post_manage")

CB_DELETE_YES = "chn:pdy:"
CB_TIMER_AT = "chn:pat:"
CB_CAPTION_RESET = "chn:bcr:"
# code -> (label, how long after now); «0» cancels the timed removal.
TIMER_CHOICES: dict[str, tuple[str, timedelta]] = {
    "h1": ("یک ساعت بعد", timedelta(hours=1)),
    "h6": ("شش ساعت بعد", timedelta(hours=6)),
    "h24": ("یک روز بعد", timedelta(days=1)),
    "d3": ("سه روز بعد", timedelta(days=3)),
    "d7": ("یک هفته بعد", timedelta(days=7)),
}
TIMER_OFF = "0"
TEXT_PROMPT = (
    "📝 متن تازهٔ پست را بفرستید (برای پست عکس یا ویدیو، زیرنویس تازه). قالب‌بندی تلگرام حفظ می‌شود و دکمه‌های "
    "پست همان می‌مانند."
)
ONLY_TEXT = "⚠️ فقط متن بفرستید؛ عکس یا ویدیوی پست عوض نمی‌شود."
CAPTION_PROMPT = (
    "💬 متن پیام کوتاهی را بفرستید که وقتی پست فوروارد می‌شود، دکمه‌ها زیر آن می‌آیند "
    f"(حداکثر {BUTTONS_CAPTION_MAX} نویسه، متن ساده).\n"
    "یک ایموجی تنها را تلگرام بزرگ و متحرک نشان می‌دهد؛ بهتر است کنارش چند کلمه بنویسید."
)
TIMER_TEXT = (
    "⏳ <b>حذف خودکار</b>\n\nربات پست را در زمان انتخاب‌شده از کانال حذف می‌کند (برای پیشنهادهای محدود و تخفیف‌ها). "
    "پیام دکمه‌های پست فورواردی هم با آن حذف می‌شود."
)


class ChannelPostEditStates(StatesGroup):
    text = State()
    caption = State()


def _button(text: str, callback_data: str, ui: dict, *, tone: str = "primary") -> InlineKeyboardButton:
    return _ikb(text, callback_data=callback_data, ui=ui, style_id="channels", style_fallback=tone)


async def _post_or_alert(callback: CallbackQuery, session: AsyncSession, tenant: ChannelTenant, prefix: str) -> ChannelPost | None:
    post_id = parse_id(callback.data, prefix)
    post = await get_post(session, tenant.shop_id, post_id) if post_id else None
    if post is None or not isinstance(callback.message, Message):
        await callback.answer(feedback.INVALID, show_alert=True)
        return None
    return post


async def _refresh_card(callback: CallbackQuery, session: AsyncSession, tenant: ChannelTenant, post_id: int) -> None:
    post = await get_post(session, tenant.shop_id, post_id)
    if post is not None and isinstance(callback.message, Message):
        await show_post(callback.message, session, tenant, post)


@router.callback_query(F.data.startswith(CB_POST_TEXT))
async def cb_post_text(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    post = await _post_or_alert(callback, session, tenant, CB_POST_TEXT) if tenant else None
    if tenant is None or post is None:
        return
    if not can_edit_text(post):
        await callback.answer("متن این پست را ربات نمی‌تواند عوض کند", show_alert=True)
        return
    await callback.answer()
    await state.clear()
    await state.update_data(**flow_data(tenant, chn_post=int(post.id)))
    await ask_text(
        callback, state, prompt=TEXT_PROMPT, cancel_code=CANCEL_CODE, fsm_state=ChannelPostEditStates.text,
        return_to=f"{CB_POST}{post.id}", edit=True,
    )


@router.message(ChannelPostEditStates.text)
async def on_post_text(message: Message, bot: Bot, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant, data = await flow_tenant(session, db_user, state, **kw)
    if tenant is None:
        await state.clear()
        await message.answer(feedback.ACTION_NOT_ALLOWED_REPLY)
        return
    if message.text is None:
        await message.answer(ONLY_TEXT)
        return
    post_id = int(data.get("chn_post") or 0)
    await state.clear()
    try:
        post = await edit_post_text(session, bot, shop_id=tenant.shop_id, post_id=post_id, text=source_html(message))
    except ValueError as exc:
        await message.answer(f"⚠️ {html.escape(user_safe_error(exc))}")
        post = await get_post(session, tenant.shop_id, post_id)
        if post is not None:
            await show_post(message, session, tenant, post, edit=False)
        return
    await message.answer("✅ متن پست در کانال عوض شد.")
    await show_post(message, session, tenant, post, edit=False)


@router.callback_query(F.data.startswith(CB_DELETE_YES))
async def cb_delete_yes(callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    post = await _post_or_alert(callback, session, tenant, CB_DELETE_YES) if tenant else None
    if tenant is None or post is None:
        return
    try:
        await delete_post(session, bot, shop_id=tenant.shop_id, post_id=int(post.id))
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await callback.answer("پست از کانال حذف شد")
    await _refresh_card(callback, session, tenant, int(post.id))


@router.callback_query(F.data.startswith(CB_POST_DELETE))
async def cb_delete(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    post = await _post_or_alert(callback, session, tenant, CB_POST_DELETE) if tenant else None
    if tenant is None or post is None:
        return
    await callback.answer()
    ui = await get_all_settings(session, reseller_id=tenant.shop_id)
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [_button("🗑 بله، از کانال حذف شود", f"{CB_DELETE_YES}{post.id}", ui, tone="danger")],
        [kb.back_button(ui, f"{CB_POST}{post.id}")],
    ])
    await safe_edit_text(
        callback.message,
        f"پست #{post.id} از کانال حذف شود؟\n\nپست و پیام دکمه‌هایش برای همهٔ اعضا پاک می‌شوند و برنمی‌گردند. "
        "آمار ورود و خرید این پست در تاریخچه می‌ماند.",
        reply_markup=markup,
    )


async def _pin(callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: BotUser, *, pinned: bool, kw: dict) -> None:
    prefix = CB_POST_PIN if pinned else CB_POST_UNPIN
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    post = await _post_or_alert(callback, session, tenant, prefix) if tenant else None
    if tenant is None or post is None:
        return
    try:
        await set_pinned(session, bot, shop_id=tenant.shop_id, post_id=int(post.id), pinned=pinned)
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await callback.answer("پست سنجاق شد" if pinned else "سنجاق برداشته شد")
    await _refresh_card(callback, session, tenant, int(post.id))


@router.callback_query(F.data.startswith(CB_POST_PIN))
async def cb_pin(callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    await _pin(callback, bot, session, db_user, pinned=True, kw=kw)


@router.callback_query(F.data.startswith(CB_POST_UNPIN))
async def cb_unpin(callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    await _pin(callback, bot, session, db_user, pinned=False, kw=kw)


def timer_markup(post: ChannelPost, ui: dict) -> InlineKeyboardMarkup:
    rows = [
        [_button(f"⏳ {label}", f"{CB_TIMER_AT}{post.id}:{code}", ui, tone="secondary")]
        for code, (label, _delay) in TIMER_CHOICES.items()
    ]
    if post.delete_after:
        rows.append([_button("✖️ لغو حذف خودکار", f"{CB_TIMER_AT}{post.id}:{TIMER_OFF}", ui, tone="danger")])
    rows.append([kb.back_button(ui, f"{CB_POST}{post.id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data.startswith(CB_TIMER_AT))
async def cb_timer_at(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    post_raw, _sep, code = (callback.data or "")[len(CB_TIMER_AT):].partition(":")
    post_id = parse_id(post_raw, "")
    if tenant is None:
        return
    if post_id is None or (code != TIMER_OFF and code not in TIMER_CHOICES):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    moment = None if code == TIMER_OFF else datetime.now(timezone.utc) + TIMER_CHOICES[code][1]
    try:
        await set_delete_after(session, shop_id=tenant.shop_id, post_id=post_id, moment=moment)
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await callback.answer("حذف خودکار لغو شد" if moment is None else "حذف خودکار تنظیم شد")
    await _refresh_card(callback, session, tenant, post_id)


@router.callback_query(F.data.startswith(CB_POST_TIMER))
async def cb_timer(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    post = await _post_or_alert(callback, session, tenant, CB_POST_TIMER) if tenant else None
    if tenant is None or post is None:
        return
    await callback.answer()
    ui = await get_all_settings(session, reseller_id=tenant.shop_id)
    await safe_edit_text(callback.message, TIMER_TEXT, reply_markup=timer_markup(post, ui))


@router.callback_query(F.data.startswith(CB_CAPTION_RESET))
async def cb_caption_reset(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    channel_id = parse_id(callback.data, CB_CAPTION_RESET)
    if tenant is None:
        return
    if not channel_id or not await set_buttons_caption(session, tenant.shop_id, channel_id, None):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    await state.clear()
    await callback.answer("متن پیش‌فرض برگشت")
    if isinstance(callback.message, Message):
        await open_card(callback.message, session, tenant, channel_id, edit=True)


@router.callback_query(F.data.startswith(CB_CAPTION))
async def cb_caption(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    channel_id = parse_id(callback.data, CB_CAPTION)
    channel = await get_channel(session, tenant.shop_id, channel_id) if tenant and channel_id else None
    if tenant is None:
        return
    if channel is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    await callback.answer()
    await state.clear()
    await state.update_data(**flow_data(tenant, chn_channel=int(channel.id)))
    reset = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="↩️ متن پیش‌فرض", callback_data=f"{CB_CAPTION_RESET}{channel.id}")
    ]])
    await ask_text(
        callback, state, prompt=CAPTION_PROMPT, cancel_code=CANCEL_CODE, fsm_state=ChannelPostEditStates.caption,
        return_to=f"{CB_CARD}{channel.id}", edit=True, extra_inline=reset,
    )


@router.message(ChannelPostEditStates.caption)
async def on_caption(message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant, data = await flow_tenant(session, db_user, state, **kw)
    if tenant is None:
        await state.clear()
        await message.answer(feedback.ACTION_NOT_ALLOWED_REPLY)
        return
    channel_id = int(data.get("chn_channel") or 0)
    try:
        saved = await set_buttons_caption(session, tenant.shop_id, channel_id, message.text or "")
    except ValueError as exc:
        await message.answer(f"⚠️ {html.escape(str(exc))}")
        return
    await state.clear()
    if not saved:
        await message.answer(feedback.ACTION_NOT_ALLOWED_REPLY)
        return
    await message.answer("✅ متن پیام دکمه‌ها ذخیره شد؛ برای پست‌های فورواردی بعدی به کار می‌رود.")
    await open_card(message, session, tenant, channel_id, edit=False)
