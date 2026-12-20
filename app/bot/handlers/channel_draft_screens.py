"""«🗂 پیش‌نویس‌ها» on a channel card: the tenant's saved posts, one draft's card, publishing it in this channel and
deleting it (after a confirmation).

Publishing a draft opens the same preview and confirmation as a new post (``channel_post_confirm``), with a new
repeat-safe request key, so the options, scheduling and «انتشار» work exactly as for a post typed now. The
tenant is resolved again on every tap; a draft or channel id of another tenant reads as missing.
"""

from __future__ import annotations

import html

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.channel_access import ChannelTenant
from app.bot.channel_post_confirm import show_confirm
from app.bot.handlers.channel_compose import flow_data
from app.bot.handlers.channel_hub import CB_CARD, CB_DRAFTS, parse_id, tenant_or_alert
from app.bot.keyboards import _ikb
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, ChannelPostDraft, ShopChannel
from app.services import bot_feedback_texts as feedback
from app.services.broadcast_media import KIND_PHOTO
from app.services.channel_drafts import delete_draft, get_draft, list_drafts
from app.services.channel_posts import new_request_key
from app.services.message_buttons import stored_inputs
from app.services.redact import user_safe_error
from app.services.shop_channels import get_channel, require_right
from app.services.users import get_all_settings

router = Router(name="channel_draft_screens")

CB_VIEW = "chn:dv:"
CB_PUBLISH = "chn:dp:"
CB_DELETE = "chn:dx:"
CB_DELETE_YES = "chn:dxy:"
EMPTY = "هنوز پیش‌نویسی ندارید. در مرحلهٔ آخر ساخت پست، «💾 ذخیره به‌عنوان پیش‌نویس» را بزنید."
PREMIUM_MARK = "<tg-emoji"


def parse_pair(data: str | None, prefix: str) -> tuple[int, int] | None:
    """(channel id, draft id) after ``prefix`` in callback data, or ``None``."""
    first, _sep, second = (data or "")[len(prefix):].partition(":")
    channel_id, draft_id = parse_id(first, ""), parse_id(second, "")
    return (channel_id, draft_id) if channel_id and draft_id else None


def _button(text: str, callback_data: str, ui: dict, *, tone: str = "primary") -> InlineKeyboardButton:
    return _ikb(text, callback_data=callback_data, ui=ui, style_id="channels", style_fallback=tone)


def _title(channel: ShopChannel) -> str:
    return html.escape(channel.title or "کانال بی‌نام")


async def show_drafts(message: Message, session: AsyncSession, tenant: ChannelTenant, channel: ShopChannel) -> None:
    drafts = await list_drafts(session, tenant.shop_id)
    ui = await get_all_settings(session, reseller_id=tenant.shop_id)
    rows = [
        [_button(f"📝 {draft.title or 'بی‌متن'}", f"{CB_VIEW}{channel.id}:{draft.id}", ui, tone="secondary")]
        for draft in drafts
    ]
    rows.append([kb.back_button(ui, f"{CB_CARD}{channel.id}")])
    intro = f"🗂 <b>پیش‌نویس‌ها</b>\n\nیکی را برای انتشار در «{_title(channel)}» انتخاب کنید."
    await safe_edit_text(message, intro if drafts else f"{intro}\n\n{EMPTY}", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


def draft_text(draft: ChannelPostDraft) -> str:
    media = {KIND_PHOTO: "عکس"}.get(draft.media_kind or "", "ویدیو") if draft.media_kind else "ندارد"
    lines = [
        f"📝 <b>{html.escape(draft.title or 'بی‌متن')}</b>",
        f"رسانه: {media} · دکمه‌ها: {len(stored_inputs(draft.buttons))}",
    ]
    if draft.text:
        # The stored text is Telegram HTML; it is shown escaped so a broken tag never breaks this screen.
        lines += ["", f"<blockquote>{html.escape(draft.text[:300])}</blockquote>"]
    return "\n".join(lines)


async def _channel_and_draft(
    callback: CallbackQuery, session: AsyncSession, tenant: ChannelTenant, prefix: str
) -> tuple[ShopChannel, ChannelPostDraft] | None:
    pair = parse_pair(callback.data, prefix)
    channel = await get_channel(session, tenant.shop_id, pair[0]) if pair else None
    draft = await get_draft(session, tenant.shop_id, pair[1]) if pair else None
    if channel is None or draft is None or not isinstance(callback.message, Message):
        await callback.answer(feedback.INVALID, show_alert=True)
        return None
    return channel, draft


@router.callback_query(F.data.startswith(CB_DRAFTS))
async def cb_drafts(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    channel_id = parse_id(callback.data, CB_DRAFTS)
    channel = await get_channel(session, tenant.shop_id, channel_id) if tenant and channel_id else None
    if tenant is None:
        return
    if channel is None or not isinstance(callback.message, Message):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    await state.clear()
    await callback.answer()
    await show_drafts(callback.message, session, tenant, channel)


@router.callback_query(F.data.startswith(CB_VIEW))
async def cb_view(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    found = await _channel_and_draft(callback, session, tenant, CB_VIEW) if tenant else None
    if found is None:
        return
    channel, draft = found
    await callback.answer()
    ui = await get_all_settings(session, reseller_id=tenant.shop_id)
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [_button("✅ انتشار در این کانال", f"{CB_PUBLISH}{channel.id}:{draft.id}", ui)],
        [_button("🗑 حذف پیش‌نویس", f"{CB_DELETE}{channel.id}:{draft.id}", ui, tone="danger")],
        [kb.back_button(ui, f"{CB_DRAFTS}{channel.id}")],
    ])
    await safe_edit_text(callback.message, draft_text(draft), reply_markup=markup)


@router.callback_query(F.data.startswith(CB_PUBLISH))
async def cb_publish(callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    """Load the draft into a new post's flow and show its preview and confirmation."""
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    found = await _channel_and_draft(callback, session, tenant, CB_PUBLISH) if tenant else None
    if found is None:
        return
    channel, draft = found
    try:
        require_right(channel, post=True)
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer()
    media = {"kind": draft.media_kind, "file_id": draft.media_file_id} if draft.media_kind and draft.media_file_id else None
    await state.clear()
    await state.update_data(**flow_data(
        tenant, chn_channel=int(channel.id), chn_request=new_request_key(), chn_text=draft.text, chn_media=media,
        chn_buttons=draft.buttons, chn_premium=PREMIUM_MARK in (draft.text or ""), chn_forward=False,
        chn_bot_premium=False,
    ))
    try:
        await show_confirm(callback.message, bot, session, tenant, channel, state)
    except ValueError as exc:
        await state.clear()
        await callback.message.answer(f"⚠️ {html.escape(user_safe_error(exc))}")


@router.callback_query(F.data.startswith(CB_DELETE_YES))
async def cb_delete_yes(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    found = await _channel_and_draft(callback, session, tenant, CB_DELETE_YES) if tenant else None
    if found is None:
        return
    channel, draft = found
    await delete_draft(session, tenant.shop_id, int(draft.id))
    await callback.answer("پیش‌نویس حذف شد")
    await show_drafts(callback.message, session, tenant, channel)


@router.callback_query(F.data.startswith(CB_DELETE))
async def cb_delete(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    found = await _channel_and_draft(callback, session, tenant, CB_DELETE) if tenant else None
    if found is None:
        return
    channel, draft = found
    await callback.answer()
    ui = await get_all_settings(session, reseller_id=tenant.shop_id)
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [_button("🗑 بله، حذف شود", f"{CB_DELETE_YES}{channel.id}:{draft.id}", ui, tone="danger")],
        [kb.back_button(ui, f"{CB_VIEW}{channel.id}:{draft.id}")],
    ])
    await safe_edit_text(
        callback.message,
        f"پیش‌نویس «{html.escape(draft.title or 'بی‌متن')}» حذف شود؟ پست‌هایی که از آن منتشر شده‌اند در کانال می‌مانند.",
        reply_markup=markup,
    )
