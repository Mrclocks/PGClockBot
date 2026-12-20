"""Staff flows that put the tenant's buttons in a channel: a new post, buttons under a post already there, the
channel's automatic buttons, and changing or removing one post's buttons.

Buttons are chosen with the shared button picker (``message_button_picker``) and checked again for the tenant
before anything reaches Telegram. Each step re-resolves the tenant and compares it with the one the flow started
with, so a flow can never continue in another shop. A new post is previewed in this chat exactly as it will
appear in the channel before staff confirm it (``channel_post_confirm``); its options, drafts and later edits
have their own modules (``channel_publish_options``, ``channel_draft_screens``, ``channel_post_manage``).
"""

from __future__ import annotations

import html
from datetime import datetime, time, timedelta, timezone

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.broadcast_media_input import has_content, media_from_message, refusal_text, source_html
from app.bot.channel_access import ChannelTenant
from app.bot.channel_post_confirm import (
    CB_FORWARD,
    CB_PUBLISH,
    CB_WHEN,
    FORWARD_OFF_TOAST,
    FORWARD_ON_TOAST,
    ComposeStates,
    forward_source,
    has_premium_emoji,
    media_from_state,
    options_from_state,
    release_source,
    show_confirm,
)
from app.bot.handlers.channel_hub import (
    CB_ATTACH,
    CB_AUTO,
    CB_CARD,
    CB_NEW_POST,
    CB_POST_CLEAR,
    CB_POST_EDIT,
    open_card,
    parse_id,
    show_card,
    show_hub,
    show_post,
    tenant_for,
    tenant_or_alert,
)
from app.bot.keyboards import _ikb
from app.bot.message_button_picker import ask_for_buttons, open_checklist, register_flow
from app.bot.nav_input import CancelEntry, ask_text, register_cancel_code
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, ChannelPost, ShopChannel
from app.services import bot_feedback_texts as feedback
from app.services.broadcast_schedule import TEHRAN, schedule_label
from app.services.channel_posts import (
    ERROR_BUTTONS_MISSING,
    ERROR_MESSAGES,
    STATUS_SCHEDULED,
    PublishRequest,
    attach_buttons,
    change_post_buttons,
    clean_post_text,
    get_post,
    new_request_key,
    publish_post,
)
from app.services.message_buttons import ButtonInput, broadcast_buttons, shop_key, stored_inputs
from app.services.redact import user_safe_error
from app.services.shop_channels import (
    get_channel,
    message_id_in_channel,
    post_link,
    require_right,
    set_auto_buttons,
)
from app.services.users import get_all_settings

router = Router(name="channel_compose")

CB_WHEN_AT = "chn:wh:"
CB_AUTO_EDIT = "chn:aue:"
CB_AUTO_OFF = "chn:auo:"
CANCEL_CODE = "chn"
FLOW_POST = "channel_post"
FLOW_ATTACH = "channel_attach"
FLOW_AUTO = "channel_auto"
FLOW_EDIT = "channel_edit"
POST_PROMPT = (
    "📝 متن پست را بفرستید، یا یک عکس یا ویدیو با زیرنویس اختیاری.\n"
    "قالب‌بندی تلگرام (پررنگ، لینک، نقل‌قول) همان‌طور که می‌فرستید در کانال می‌آید.\n\n"
    "ℹ️ ایموجی پریمیوم: اگر ربات اجازهٔ فرستادن آن را نداشته باشد، فقط با فوروارد پیام خودتان در کانال می‌ماند؛ "
    "آن وقت پست با نام شما منتشر می‌شود و دکمه‌ها از پست جدا می‌شوند و در پیام کوتاهی زیر آن می‌آیند. پیش از "
    "انتشار پیش‌نمایش را می‌بینید و روش را خودتان انتخاب می‌کنید."
)
ATTACH_PROMPT = (
    "🔘 پستی را که می‌خواهید زیرش دکمه بیاید از همین کانال برای ربات فوروارد کنید، یا لینک پست را بفرستید "
    "(مثل https://t.me/name/123).\nاگر پست دکمه داشته باشد، دکمه‌های تازه جای آن‌ها را می‌گیرند."
)
EXPIRED = "این مرحله منقضی شده؛ از «کانال‌ها» دوباره شروع کنید."
NO_BUTTONS_CHOSEN = "دکمه‌ای انتخاب نشد؛ چیزی تغییر نکرد."
PUBLISHED = "✅ پست با دکمه‌هایش در کانال منتشر شد."


class AttachStates(StatesGroup):
    ref = State()


async def _reopen_hub(message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    await state.clear()
    tenant = await tenant_for(
        session, db_user, is_reseller_bot=bool(kw.get("is_reseller_bot")), reseller_owner_id=kw.get("reseller_owner_id")
    )
    if tenant is not None:
        await show_hub(message, session, tenant, edit=False)


register_cancel_code(CANCEL_CODE, CancelEntry(reopen=_reopen_hub))


def flow_data(tenant: ChannelTenant, **values: object) -> dict[str, object]:
    return {"chn_shop": shop_key(tenant.shop_id), **values}


async def flow_tenant(
    session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object
) -> tuple[ChannelTenant | None, dict]:
    """The tenant, only when it is still the one this flow started in."""
    tenant = await tenant_for(
        session, db_user, is_reseller_bot=bool(kw.get("is_reseller_bot")), reseller_owner_id=kw.get("reseller_owner_id")
    )
    data = await state.get_data()
    if tenant is None or data.get("chn_shop") != shop_key(tenant.shop_id):
        return None, data
    return tenant, data


async def _usable_channel(
    callback: CallbackQuery, session: AsyncSession, tenant: ChannelTenant, prefix: str, *, post: bool = False,
    edit: bool = False,
) -> ShopChannel | None:
    channel_id = parse_id(callback.data, prefix)
    channel = await get_channel(session, tenant.shop_id, channel_id) if channel_id else None
    try:
        return require_right(channel, post=post, edit=edit)
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return None


def _result_markup(ui: dict, channel: ShopChannel, link: str | None) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text="🔗 مشاهدهٔ پست", url=link)]] if link else []
    rows.append([kb.back_button(ui, f"{CB_CARD}{channel.id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data.startswith(CB_NEW_POST))
async def cb_new_post(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    if tenant is None:
        return
    channel = await _usable_channel(callback, session, tenant, CB_NEW_POST, post=True)
    if channel is None:
        return
    await callback.answer()
    await state.clear()
    await state.update_data(**flow_data(tenant, chn_channel=int(channel.id), chn_request=new_request_key()))
    await ask_text(
        callback, state, prompt=POST_PROMPT, cancel_code=CANCEL_CODE, fsm_state=ComposeStates.text,
        return_to=f"{CB_CARD}{channel.id}", edit=True,
    )


@router.message(ComposeStates.text)
async def on_post_text(message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant, data = await flow_tenant(session, db_user, state, **kw)
    if tenant is None:
        await state.clear()
        await message.answer(EXPIRED)
        return
    if not has_content(message):
        await message.answer(refusal_text(message))
        return
    media = media_from_message(message)
    try:
        body = clean_post_text(source_html(message), with_media=media is not None)
    except ValueError as exc:
        await message.answer(f"⚠️ {html.escape(user_safe_error(exc))}")
        return
    media_data = {"kind": media.kind, "file_id": media.file_id} if media is not None else None
    await state.update_data(
        chn_text=body, chn_media=media_data, chn_source=[int(message.chat.id), int(message.message_id)],
        chn_premium=has_premium_emoji(message), chn_forward=False, chn_bot_premium=False,
    )
    # Only a text with premium emoji may be forwarded as it is (now or when a scheduled post is due), so only
    # that message stays until the flow ends; any other typed post is tidied away like every input.
    await ask_for_buttons(message, state, flow=FLOW_POST, shop_id=tenant.shop_id, keep_input=has_premium_emoji(message))


async def _post_buttons_chosen(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser, buttons: list[ButtonInput],
    **kw: object,
) -> None:
    message = callback.message
    tenant, data = await flow_tenant(session, db_user, state, **kw)
    if tenant is None or not isinstance(message, Message):
        await state.clear()
        return
    channel = await get_channel(session, tenant.shop_id, int(data.get("chn_channel") or 0))
    try:
        require_right(channel, post=True)
        stored = await broadcast_buttons(session, buttons, shop_id=tenant.shop_id)
        await state.update_data(chn_buttons=stored)
        await show_confirm(message, callback.bot, session, tenant, channel, state)
    except ValueError as exc:
        await state.clear()
        await message.answer(f"⚠️ {html.escape(user_safe_error(exc))}")


@router.callback_query(F.data == CB_FORWARD, ComposeStates.confirm)
async def cb_forward(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    """Switch between forwarding the staff member's own message and a copy sent by the bot, and show the post
    again as the channel will now get it."""
    tenant, data = await flow_tenant(session, db_user, state, **kw)
    channel = await get_channel(session, tenant.shop_id, int(data.get("chn_channel") or 0)) if tenant else None
    if tenant is None or channel is None or not isinstance(callback.message, Message):
        await callback.answer(feedback.ACTION_NOT_ALLOWED, show_alert=True)
        return
    forward = not bool(data.get("chn_forward"))
    await state.update_data(chn_forward=forward)
    await callback.answer(FORWARD_ON_TOAST if forward else FORWARD_OFF_TOAST)
    await callback.message.edit_reply_markup(reply_markup=None)
    try:
        await show_confirm(callback.message, callback.bot, session, tenant, channel, state)
    except ValueError as exc:
        await state.clear()
        await callback.message.answer(f"⚠️ {html.escape(user_safe_error(exc))}")


register_flow(FLOW_POST, _post_buttons_chosen, send_label="✅ ادامه")


def quick_send_times(now: datetime | None = None) -> dict[str, tuple[str, datetime]]:
    """The bot's schedule choices (code -> label, UTC moment): soon, or tomorrow morning and evening in Tehran."""
    now = now or datetime.now(timezone.utc)
    tomorrow = now.astimezone(TEHRAN).date() + timedelta(days=1)

    def at(hour: int) -> datetime:
        return datetime.combine(tomorrow, time(hour, 0), tzinfo=TEHRAN).astimezone(timezone.utc)

    return {
        "h1": ("یک ساعت بعد", now + timedelta(hours=1)),
        "h3": ("سه ساعت بعد", now + timedelta(hours=3)),
        "t9": ("فردا ساعت ۹ صبح", at(9)),
        "t20": ("فردا ساعت ۸ شب", at(20)),
    }


@router.callback_query(F.data == CB_WHEN, ComposeStates.confirm)
async def cb_when(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    """«⏰ زمان‌بندی»: pick when the post goes out; nothing is stored until a time is chosen."""
    tenant, data = await flow_tenant(session, db_user, state, **kw)
    if tenant is None or not isinstance(callback.message, Message):
        await callback.answer(feedback.ACTION_NOT_ALLOWED, show_alert=True)
        return
    await callback.answer()
    ui = await get_all_settings(session, reseller_id=tenant.shop_id)
    rows = [
        [_ikb(f"⏰ {label}", callback_data=f"{CB_WHEN_AT}{code}", ui=ui, style_id="channels", style_fallback="primary")]
        for code, (label, _moment) in quick_send_times().items()
    ]
    rows.append([kb.back_button(ui, f"{CB_CARD}{int(data.get('chn_channel') or 0)}")])
    await callback.message.edit_reply_markup(reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


async def _publish(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: BotUser, state: FSMContext,
    *, send_after: datetime | None, kw: dict,
) -> None:
    """Publish or schedule, then go back to the channel's card with the outcome on top of it.

    The confirmation turns into the card, so the preview above it leaves with this step; the staff member's
    typed post goes too, unless a scheduled forward still needs it (the delivery removes it then).
    """
    tenant, data = await flow_tenant(session, db_user, state, **kw)
    if tenant is None or not isinstance(callback.message, Message):
        await state.clear()
        await callback.answer(feedback.ACTION_NOT_ALLOWED, show_alert=True)
        return
    await callback.answer("در حال انتشار…" if send_after is None else "در حال زمان‌بندی…")
    await callback.message.edit_reply_markup(reply_markup=None)
    request = PublishRequest(
        channel_id=int(data.get("chn_channel") or 0), text=str(data.get("chn_text") or ""),
        buttons=data.get("chn_buttons"), media=media_from_state(data), request_key=data.get("chn_request"),
        created_by=str(db_user.telegram_id), send_after=send_after, forward_from=forward_source(data),
        options=options_from_state(data),
    )
    await state.clear()
    if request.forward_from is None or send_after is None:
        release_source(callback.message, data)
    try:
        post = await publish_post(session, bot, shop_id=tenant.shop_id, request=request)
    except ValueError as exc:
        await _show_outcome(callback.message, session, tenant, request.channel_id, f"⚠️ {html.escape(user_safe_error(exc))}")
        return
    channel = await get_channel(session, tenant.shop_id, int(post.channel_id))
    notice, link = publish_outcome(post, channel)
    await _show_outcome(callback.message, session, tenant, int(post.channel_id), notice, link=link)


def publish_outcome(post: ChannelPost, channel: ShopChannel | None) -> tuple[str, str | None]:
    """The line shown on top of the channel card after publishing, and the post's link when it is out."""
    if post.status == STATUS_SCHEDULED and post.send_after is not None:
        return f"⏰ پست زمان‌بندی شد برای {schedule_label(post.send_after)}. تا آن موقع از «پست‌های اخیر» لغو می‌شود.", None
    link = post_link(channel, post.message_id) if channel else None
    if post.error == ERROR_BUTTONS_MISSING:
        return f"⚠️ {ERROR_MESSAGES[ERROR_BUTTONS_MISSING]}", link
    return PUBLISHED, link


async def _show_outcome(
    message: Message, session: AsyncSession, tenant: ChannelTenant, channel_id: int, notice: str, *,
    link: str | None = None,
) -> None:
    """The channel card in place of the confirmation; a channel that is gone leaves the notice alone."""
    channel = await get_channel(session, tenant.shop_id, channel_id)
    if channel is None:
        await message.answer(notice)
        return
    await show_card(message, session, tenant, channel, edit=True, notice=notice, link=link)


@router.callback_query(F.data == CB_PUBLISH, ComposeStates.confirm)
async def cb_publish(callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    await _publish(callback, bot, session, db_user, state, send_after=None, kw=kw)


@router.callback_query(F.data.startswith(CB_WHEN_AT), ComposeStates.confirm)
async def cb_when_at(callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    choice = quick_send_times().get((callback.data or "")[len(CB_WHEN_AT):])
    if choice is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    await _publish(callback, bot, session, db_user, state, send_after=choice[1], kw=kw)


@router.callback_query(F.data.startswith(CB_ATTACH))
async def cb_attach(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    if tenant is None:
        return
    channel = await _usable_channel(callback, session, tenant, CB_ATTACH, edit=True)
    if channel is None:
        return
    await callback.answer()
    await state.clear()
    await state.update_data(**flow_data(tenant, chn_channel=int(channel.id)))
    await ask_text(
        callback, state, prompt=ATTACH_PROMPT, cancel_code=CANCEL_CODE, fsm_state=AttachStates.ref,
        return_to=f"{CB_CARD}{channel.id}", edit=True,
    )


def _forwarded_message_id(message: Message, channel: ShopChannel) -> int | None:
    origin = message.forward_origin
    chat = getattr(origin, "chat", None)
    if chat is None or int(chat.id) != int(channel.chat_id):
        return None
    return int(getattr(origin, "message_id", 0) or 0) or None


@router.message(AttachStates.ref)
async def on_attach_ref(message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant, data = await flow_tenant(session, db_user, state, **kw)
    channel = await get_channel(session, tenant.shop_id, int(data.get("chn_channel") or 0)) if tenant else None
    if tenant is None or channel is None:
        await state.clear()
        await message.answer(EXPIRED)
        return
    if message.forward_origin is not None:
        message_id = _forwarded_message_id(message, channel)
        if message_id is None:
            await message.answer("⚠️ این پست از همین کانال نیست؛ پستی از همین کانال را فوروارد کنید.")
            return
    else:
        try:
            message_id = message_id_in_channel(channel, message.text or "")
        except ValueError as exc:
            await message.answer(f"⚠️ {html.escape(str(exc))}")
            return
    snippet = (message.text or message.caption or "") if message.forward_origin is not None else ""
    await state.update_data(chn_message=message_id, chn_snippet=snippet[:500])
    await ask_for_buttons(message, state, flow=FLOW_ATTACH, shop_id=tenant.shop_id)


async def _attach_chosen(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser, buttons: list[ButtonInput],
    **kw: object,
) -> None:
    message = callback.message
    tenant, data = await flow_tenant(session, db_user, state, **kw)
    await state.clear()
    if tenant is None or not isinstance(message, Message):
        return
    channel = await get_channel(session, tenant.shop_id, int(data.get("chn_channel") or 0))
    ui = await get_all_settings(session, reseller_id=tenant.shop_id)
    if channel is None:
        await message.answer(EXPIRED)
        return
    if not buttons:
        await message.answer(NO_BUTTONS_CHOSEN, reply_markup=_result_markup(ui, channel, None))
        return
    try:
        stored = await broadcast_buttons(session, buttons, shop_id=tenant.shop_id)
        post = await attach_buttons(
            session, callback.bot, shop_id=tenant.shop_id, channel_id=int(channel.id), message_id=data.get("chn_message"),
            buttons=stored, text=str(data.get("chn_snippet") or ""), created_by=str(db_user.telegram_id),
        )
    except ValueError as exc:
        await message.answer(f"⚠️ {html.escape(user_safe_error(exc))}", reply_markup=_result_markup(ui, channel, None))
        return
    link = post_link(channel, post.message_id)
    await message.answer("✅ دکمه‌ها زیر پست قرار گرفتند.", reply_markup=_result_markup(ui, channel, link))


register_flow(FLOW_ATTACH, _attach_chosen, send_label="✅ گذاشتن زیر پست")


def _auto_text(channel: ShopChannel) -> str:
    count = len(stored_inputs(channel.auto_buttons))
    state = f"روشن · {count} دکمه" if channel.auto_enabled and count else "خاموش"
    lines = [
        f"⚙️ <b>دکمهٔ خودکار · {html.escape(channel.title or 'بی‌نام')}</b>",
        "",
        "وقتی روشن است، زیر هر پست تازه‌ای که در کانال منتشر شود همین دکمه‌ها می‌آیند. پست‌هایی که خودشان دکمه "
        "دارند و آلبوم‌ها دست نمی‌خورند.",
        "",
        f"وضعیت: {state}",
    ]
    if not channel.can_edit:
        lines += ["", "⚠️ ربات اجازهٔ ویرایش پیام‌های کانال را ندارد؛ تا آن را ندهید دکمه‌ای اضافه نمی‌شود."]
    return "\n".join(lines)


async def show_auto(message: Message, session: AsyncSession, tenant: ChannelTenant, channel: ShopChannel) -> None:
    ui = await get_all_settings(session, reseller_id=tenant.shop_id)
    rows = [[_ikb("✏️ انتخاب دکمه‌ها", callback_data=f"{CB_AUTO_EDIT}{channel.id}", ui=ui, style_id="channels",
                  style_fallback="primary")]]
    if channel.auto_enabled:
        rows.append([_ikb("⏸ خاموش کردن", callback_data=f"{CB_AUTO_OFF}{channel.id}", ui=ui, style_id="channels",
                          style_fallback="danger")])
    rows.append([kb.back_button(ui, f"{CB_CARD}{channel.id}")])
    await safe_edit_text(message, _auto_text(channel), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith(CB_AUTO_EDIT))
async def cb_auto_edit(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    if tenant is None:
        return
    channel = await _usable_channel(callback, session, tenant, CB_AUTO_EDIT)
    if channel is None:
        return
    await callback.answer()
    await state.clear()
    await open_checklist(
        callback, state, session, flow=FLOW_AUTO, shop_id=tenant.shop_id, initial=stored_inputs(channel.auto_buttons),
        flow_data=flow_data(tenant, chn_channel=int(channel.id)),
    )


@router.callback_query(F.data.startswith(CB_AUTO_OFF))
async def cb_auto_off(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    if tenant is None:
        return
    channel = await _usable_channel(callback, session, tenant, CB_AUTO_OFF)
    if channel is None or not isinstance(callback.message, Message):
        return
    await set_auto_buttons(session, tenant.shop_id, int(channel.id), enabled=False, buttons=channel.auto_buttons)
    await session.refresh(channel)
    await callback.answer("دکمهٔ خودکار خاموش شد")
    await show_auto(callback.message, session, tenant, channel)


@router.callback_query(F.data.startswith(CB_AUTO))
async def cb_auto(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    if tenant is None:
        return
    channel = await _usable_channel(callback, session, tenant, CB_AUTO)
    if channel is None or not isinstance(callback.message, Message):
        return
    await state.clear()
    await callback.answer()
    await show_auto(callback.message, session, tenant, channel)


async def _auto_chosen(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser, buttons: list[ButtonInput],
    **kw: object,
) -> None:
    message = callback.message
    tenant, data = await flow_tenant(session, db_user, state, **kw)
    await state.clear()
    if tenant is None or not isinstance(message, Message):
        return
    channel_id = int(data.get("chn_channel") or 0)
    try:
        stored = await broadcast_buttons(session, buttons, shop_id=tenant.shop_id) if buttons else None
        done = await set_auto_buttons(session, tenant.shop_id, channel_id, enabled=bool(stored), buttons=stored)
    except ValueError as exc:
        await message.answer(f"⚠️ {html.escape(user_safe_error(exc))}")
        return
    channel = await get_channel(session, tenant.shop_id, channel_id) if done else None
    if channel is None:
        await message.answer(EXPIRED)
        return
    await message.answer("✅ دکمهٔ خودکار ذخیره شد." if stored else "دکمهٔ خودکار خاموش شد.")
    await open_card(message, session, tenant, channel_id, edit=False)


async def _auto_back(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    tenant, data = await flow_tenant(session, db_user, state, **kw)
    await state.clear()
    if tenant is not None and isinstance(callback.message, Message):
        await open_card(callback.message, session, tenant, int(data.get("chn_channel") or 0), edit=True)


register_flow(FLOW_AUTO, _auto_chosen, back=_auto_back, send_label="✅ ذخیره")


async def _usable_post(callback: CallbackQuery, session: AsyncSession, tenant: ChannelTenant, prefix: str):
    post_id = parse_id(callback.data, prefix)
    post = await get_post(session, tenant.shop_id, post_id) if post_id else None
    if post is None:
        await callback.answer(feedback.INVALID, show_alert=True)
    return post


@router.callback_query(F.data.startswith(CB_POST_EDIT))
async def cb_post_edit(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    if tenant is None:
        return
    post = await _usable_post(callback, session, tenant, CB_POST_EDIT)
    if post is None:
        return
    await callback.answer()
    await state.clear()
    await open_checklist(
        callback, state, session, flow=FLOW_EDIT, shop_id=tenant.shop_id, initial=stored_inputs(post.buttons),
        flow_data=flow_data(tenant, chn_post=int(post.id)),
    )


async def _change_buttons(
    message: Message, bot: Bot, session: AsyncSession, tenant: ChannelTenant, post_id: int, buttons: str | None
) -> None:
    try:
        post = await change_post_buttons(session, bot, shop_id=tenant.shop_id, post_id=post_id, buttons=buttons)
    except ValueError as exc:
        await message.answer(f"⚠️ {html.escape(user_safe_error(exc))}")
        return
    await message.answer("✅ دکمه‌های پست عوض شد." if buttons else "✅ دکمه‌ها از پست برداشته شد.")
    await show_post(message, session, tenant, post, edit=False)


async def _edit_chosen(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser, buttons: list[ButtonInput],
    **kw: object,
) -> None:
    message = callback.message
    tenant, data = await flow_tenant(session, db_user, state, **kw)
    await state.clear()
    if tenant is None or not isinstance(message, Message):
        return
    if not buttons:
        await message.answer(NO_BUTTONS_CHOSEN)
        return
    try:
        stored = await broadcast_buttons(session, buttons, shop_id=tenant.shop_id)
    except ValueError as exc:
        await message.answer(f"⚠️ {html.escape(user_safe_error(exc))}")
        return
    await _change_buttons(message, callback.bot, session, tenant, int(data.get("chn_post") or 0), stored)


async def _edit_back(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    tenant, data = await flow_tenant(session, db_user, state, **kw)
    await state.clear()
    post = await get_post(session, tenant.shop_id, int(data.get("chn_post") or 0)) if tenant else None
    if post is not None and isinstance(callback.message, Message):
        await show_post(callback.message, session, tenant, post)


register_flow(FLOW_EDIT, _edit_chosen, back=_edit_back, send_label="✅ ذخیره")


@router.callback_query(F.data.startswith(CB_POST_CLEAR))
async def cb_post_clear(callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: BotUser, **kw: object) -> None:
    tenant = await tenant_or_alert(callback, session, db_user, **kw)
    if tenant is None:
        return
    post = await _usable_post(callback, session, tenant, CB_POST_CLEAR)
    if post is None or not isinstance(callback.message, Message):
        return
    await callback.answer()
    await _change_buttons(callback.message, bot, session, tenant, int(post.id), None)
