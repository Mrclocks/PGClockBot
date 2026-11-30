"""Platform broadcast from the bot: show the message exactly as customers will get it, then confirm.

Typing the text used to queue the broadcast at once. Now the owner is asked for buttons
(``message_button_picker``), then sees the real message with them and a confirm card with the audience
size; only «ارسال» queues it, once (the card carries a request token, so a second tap returns the
broadcast already queued).
"""

from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.auth import require_bot_owner_handler
from app.bot.broadcast_media_input import (
    MEDIA_DATA_KEY,
    answer_preview,
    has_content,
    refusal_text,
    media_data,
    media_from_data,
    media_from_message,
    source_html,
)
from app.bot.message_button_picker import ask_for_buttons, register_flow
from app.bot.nav_inline import with_inline_back
from app.bot.nav_input import finish_text_step
from app.bot.share_toggle import SHARE_HINT, refresh_preview, share_toast, share_toggle_button
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.broadcast_audience import describe, make_spec
from app.services.broadcast_queue import (
    BroadcastRequest,
    clean_platform_text,
    count_platform_targets,
    new_request_token,
    queue_broadcast,
)
from app.services.message_buttons import ButtonInput, broadcast_buttons, preview_keyboard, sender_miniapp_url, sender_screen_labels
from app.services.redact import user_safe_error
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)
router = Router(name="admin_broadcast_confirm")

CB_SEND = "adm:bc:go"
CB_DROP = "adm:bc:no"
CB_SHARE = "adm:bc:sh"
FLOW = "platform_broadcast"
HUB_CALLBACK = "nv:adm:broadcast"
REJECTED_BY_TELEGRAM = "⚠️ تلگرام این متن را نپذیرفت (احتمالاً لینک یا برچسب نادرست). متن را اصلاح و دوباره بفرستید."
DROPPED = "ارسال لغو شد؛ پیامی فرستاده نشد."
STALE_CONFIRM = "این تأیید دیگر معتبر نیست (قبلاً ارسال یا لغو شده)."


class BroadcastConfirmStates(StatesGroup):
    confirm = State()


def confirm_markup(total: int, *, share: bool | None = None) -> InlineKeyboardMarkup:
    """«ارسال» and «لغو»; with buttons on the message (``share`` not None) also the «قابل فوروارد» switch."""
    rows = [[InlineKeyboardButton(text=f"✅ ارسال برای {total} نفر", callback_data=CB_SEND)]]
    if share is not None:
        rows.append([share_toggle_button(share, CB_SHARE)])
    rows.append([InlineKeyboardButton(text="✖️ لغو ارسال", callback_data=CB_DROP)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _back(session: AsyncSession) -> InlineKeyboardMarkup:
    return with_inline_back(None, await get_all_settings(session), HUB_CALLBACK)


async def preview_broadcast(message: Message, state: FSMContext, session: AsyncSession, *, audience: str) -> None:
    """Check the text (or the photo or video and its caption), then ask for buttons; the preview comes after."""
    back = await _back(session)
    if not has_content(message):
        # The step stays open: the owner sends the photo, video or text again.
        await message.answer(refusal_text(message), reply_markup=back)
        return
    media = media_from_message(message)
    try:
        body = clean_platform_text(source_html(message), with_media=media is not None)
        await count_platform_targets(session, audience)
    except ValueError as exc:
        await finish_text_step(message, state, text=f"⚠️ {html.escape(user_safe_error(exc))}", inline=back)
        await state.clear()
        return
    await state.update_data(bc_text=body, bc_audience=audience, **{MEDIA_DATA_KEY: media_data(media)})
    await ask_for_buttons(message, state, flow=FLOW, shop_id=None)


async def _preview(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser, buttons: list[ButtonInput], **_: object
) -> None:
    """Send the message as customers will see it, buttons included, and ask to confirm; nothing is queued yet."""
    message = callback.message
    if not isinstance(message, Message):
        return
    data = await state.get_data()
    body, audience = str(data.get("bc_text") or ""), str(data.get("bc_audience") or "")
    back = await _back(session)
    try:
        stored = await broadcast_buttons(session, buttons, shop_id=None)
        total = await count_platform_targets(session, audience)
    except ValueError as exc:
        await state.clear()
        await message.answer(f"⚠️ {html.escape(user_safe_error(exc))}", reply_markup=back)
        return
    rows = preview_keyboard(
        stored, await sender_screen_labels(session, None), miniapp_url=await sender_miniapp_url(session, None)
    )
    try:
        preview = await answer_preview(
            message, body, media_from_data(data), markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
        )
    except TelegramBadRequest:
        logger.info("broadcast preview rejected by Telegram", exc_info=True)
        await state.clear()
        await message.answer(REJECTED_BY_TELEGRAM, reply_markup=back)
        return
    await state.set_state(BroadcastConfirmStates.confirm)
    await state.update_data(
        bc_buttons=stored, bc_token=new_request_token(), bc_share=False, bc_total=total, bc_preview=preview.message_id
    )
    label = html.escape(describe(make_spec(audience, shop_id=None)))
    hint = f"\n\n{SHARE_HINT}" if stored else ""
    await message.answer(
        f"👆 پیش‌نمایش پیام بالا.\nبرای «{label}» ({total} نفر) فرستاده شود؟{hint}",
        reply_markup=confirm_markup(total, share=False if stored else None),
    )


register_flow(FLOW, _preview)


@router.callback_query(F.data == CB_SEND, BroadcastConfirmStates.confirm)
@require_bot_owner_handler
async def send_confirmed(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext) -> None:
    data = await state.get_data()
    back = await _back(session)
    try:
        log = await queue_broadcast(
            session,
            text=str(data.get("bc_text") or ""),
            audience=str(data.get("bc_audience") or ""),
            created_by=str(db_user.telegram_id),
            request=BroadcastRequest(
                data.get("bc_token"), data.get("bc_buttons"), media=media_from_data(data),
                share_buttons=bool(data.get("bc_share")) and bool(data.get("bc_buttons")),
            ),
        )
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await state.clear()
    await callback.answer()
    rows = [[InlineKeyboardButton(text="📜 وضعیت این ارسال", callback_data=f"bch:v:{log.id}")], *back.inline_keyboard]
    if callback.message:
        await safe_edit_text(
            callback.message,
            f"✅ در صف ارسال قرار گرفت\nمخاطبان: {log.total}\nارسال به‌تدریج انجام می‌شود؛ پیشرفت را از «تاریخچهٔ ارسال‌ها» ببینید.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )


@router.callback_query(F.data == CB_SHARE, BroadcastConfirmStates.confirm)
@require_bot_owner_handler
async def toggle_share(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext) -> None:
    """Flip «قابل فوروارد» on the pending confirm card; nothing is queued."""
    data = await state.get_data()
    if not data.get("bc_buttons"):
        await callback.answer(STALE_CONFIRM, show_alert=True)
        return
    share = not bool(data.get("bc_share"))
    await state.update_data(bc_share=share)
    await callback.answer(share_toast(share))
    if isinstance(callback.message, Message):
        await callback.message.edit_reply_markup(reply_markup=confirm_markup(int(data.get("bc_total") or 0), share=share))
        await refresh_preview(
            callback.bot, chat_id=callback.message.chat.id, message_id=data.get("bc_preview"), session=session,
            stored=data.get("bc_buttons"), shop_id=None, share=share,
        )


@router.callback_query(F.data.in_({CB_SEND, CB_DROP, CB_SHARE}))
async def drop_broadcast(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    """«لغو» while the confirmation is pending; on a stale card (already sent or cancelled) only an alert.

    A stale card must keep its text: after a double tap on «ارسال» it shows the queued broadcast.
    """
    if await state.get_state() != BroadcastConfirmStates.confirm.state:
        await callback.answer(STALE_CONFIRM, show_alert=True)
        return
    await state.clear()
    await callback.answer(feedback.CANCELLED)
    if callback.message:
        await safe_edit_text(callback.message, DROPPED, reply_markup=await _back(session))
