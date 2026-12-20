"""The confirmation screen's extras for a new channel post: publishing options and saving the post as a draft.

«⚙️ گزینه‌های انتشار» switches the confirmation's buttons to three settings: «بی‌صدا» (no notification),
«جلوگیری از فوروارد و ذخیره» and the link preview (shown, off, or above the text; only a text post the bot sends
itself has one). The choices stay in the flow's data until the post is published or scheduled. «💾 ذخیره به‌عنوان
پیش‌نویس» keeps the post's text, media and buttons for later; the flow stays open. Every step re-checks that
the flow still belongs to the person's current tenant.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.channel_post_confirm import (
    CB_OPTIONS,
    CB_SAVE_DRAFT,
    PREVIEW_NAMES,
    ComposeStates,
    confirm_markup,
    confirm_text,
    forward_source,
    media_from_state,
    options_from_state,
)
from app.bot.handlers.channel_compose import flow_tenant
from app.bot.message_button_picker import back_row
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.channel_drafts import DraftContent, save_draft
from app.services.channel_posts import LINK_PREVIEWS, PostOptions
from app.services.redact import user_safe_error
from app.services.shop_channels import get_channel
from app.services.users import get_all_settings

router = Router(name="channel_publish_options")

CB_SILENT = "chn:o:s"
CB_PROTECT = "chn:o:p"
CB_PREVIEW = "chn:o:l"
CB_BACK = "chn:o:b"
OPTIONS_TEXT = (
    "⚙️ <b>گزینه‌های انتشار</b>\n\n"
    "🔕 بی‌صدا: اعضای کانال برای این پست اعلان نمی‌گیرند.\n"
    "🔒 جلوگیری از فوروارد و ذخیره: پست را نمی‌شود فوروارد، کپی یا ذخیره کرد.\n"
    "🔗 پیش‌نمایش لینک: برای پست متنی که ربات خودش می‌فرستد."
)
DRAFT_SAVED = "💾 در پیش‌نویس‌ها ذخیره شد؛ از کارت کانال «🗂 پیش‌نویس‌ها» باز می‌شود"
DRAFT_FORWARD_NOTE = "پیش‌نویس با ارسال توسط ربات منتشر می‌شود؛ فوروارد برای پیش‌نویس در دسترس نیست"


def _switch(on: bool) -> str:
    return "روشن ✅" if on else "خاموش"


def options_markup(options: PostOptions, *, preview_applies: bool) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=f"🔕 بی‌صدا: {_switch(options.silent)}", callback_data=CB_SILENT)],
        [InlineKeyboardButton(text=f"🔒 جلوگیری از فوروارد و ذخیره: {_switch(options.protect)}", callback_data=CB_PROTECT)],
    ]
    if preview_applies:
        rows.append([InlineKeyboardButton(
            text=f"🔗 پیش‌نمایش لینک: {PREVIEW_NAMES[options.link_preview]}", callback_data=CB_PREVIEW
        )])
    rows.append(back_row(CB_BACK))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _preview_applies(data: dict) -> bool:
    return media_from_state(data) is None and forward_source(data) is None


def next_preview(current: str) -> str:
    """The link preview setting after ``current``: shown → off → above the text → shown."""
    index = LINK_PREVIEWS.index(current) if current in LINK_PREVIEWS else 0
    return LINK_PREVIEWS[(index + 1) % len(LINK_PREVIEWS)]


async def _open_flow(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, kw: dict):
    tenant, data = await flow_tenant(session, db_user, state, **kw)
    if tenant is None or not isinstance(callback.message, Message):
        await callback.answer(feedback.ACTION_NOT_ALLOWED, show_alert=True)
        return None, data
    return tenant, data


async def _show_options(message: Message, data: dict) -> None:
    await message.edit_text(
        OPTIONS_TEXT, reply_markup=options_markup(options_from_state(data), preview_applies=_preview_applies(data))
    )


@router.callback_query(F.data == CB_OPTIONS, ComposeStates.confirm)
async def cb_options(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant, data = await _open_flow(callback, session, db_user, state, kw)
    if tenant is None:
        return
    await callback.answer()
    await _show_options(callback.message, data)


@router.callback_query(F.data.in_({CB_SILENT, CB_PROTECT, CB_PREVIEW}), ComposeStates.confirm)
async def cb_option(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    """Switch one option and show the options again."""
    tenant, data = await _open_flow(callback, session, db_user, state, kw)
    if tenant is None:
        return
    options = options_from_state(data)
    if callback.data == CB_SILENT:
        change = {"chn_silent": not options.silent}
    elif callback.data == CB_PROTECT:
        change = {"chn_protect": not options.protect}
    else:
        change = {"chn_preview": next_preview(options.link_preview)}
    await state.update_data(**change)
    await callback.answer()
    await _show_options(callback.message, {**data, **change})


@router.callback_query(F.data == CB_BACK, ComposeStates.confirm)
async def cb_options_back(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    """Back to the confirmation, which now lists the chosen options."""
    tenant, data = await _open_flow(callback, session, db_user, state, kw)
    channel = await get_channel(session, tenant.shop_id, int(data.get("chn_channel") or 0)) if tenant else None
    if tenant is None:
        return
    if channel is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    await callback.answer()
    ui = await get_all_settings(session, reseller_id=tenant.shop_id)
    await callback.message.edit_text(confirm_text(channel, data), reply_markup=confirm_markup(ui, int(channel.id), data))


@router.callback_query(F.data == CB_SAVE_DRAFT, ComposeStates.confirm)
async def cb_save_draft(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    """Keep this post as a draft; the confirmation stays open so it can still be published now."""
    tenant, data = await _open_flow(callback, session, db_user, state, kw)
    if tenant is None:
        return
    media = media_from_state(data)
    content = DraftContent(
        text=str(data.get("chn_text") or ""), media_kind=media.kind if media else None,
        media_file_id=media.file_id if media else None, buttons=data.get("chn_buttons") or None,
    )
    try:
        await save_draft(session, tenant.shop_id, content, created_by=str(db_user.telegram_id))
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    note = f"\n{DRAFT_FORWARD_NOTE}" if forward_source(data) is not None else ""
    await callback.answer(f"{DRAFT_SAVED}{note}", show_alert=True)
