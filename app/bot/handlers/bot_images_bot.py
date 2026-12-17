"""Image settings sent as a photo in the owner and shop bots: the QR background and the bot's profile photo.

Opened from settings › «تحویل سرویس» › «QR اشتراک» and settings › «فروشگاه» › «پروفایل تلگرام ربات».
``owner_router`` serves the platform owner (behind the owner gate); ``shop_router`` a shop with
the ``shop_settings`` permission, for its own settings and its own bot. The image is checked and
stored by ``bot_images``. Callback data: ``img:<a|r>:<q|p>:<h|u|x|X>``.
"""

from __future__ import annotations

import html
import logging
from dataclasses import dataclass
from io import BytesIO

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.handlers.button_colors import shop_settings_shop_id
from app.bot.nav_input import ask_text, finish_text_step
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, ResellerProfile
from app.services import bot_feedback_texts as feedback
from app.services import bot_images
from app.services.qrcode_gen import QR_BACKGROUND_KEY
from app.services.secret_box import reveal_bot_token
from app.services.setup_wizard import current_setup_values
from app.services.user_errors import domain_error_text
from app.services.users import get_setting

logger = logging.getLogger(__name__)
owner_router = Router(name="bot_images_owner")
shop_router = Router(name="bot_images_shop")

ROOT = "img"
_STATE_KEY = "img_upload"
_CANCEL_CODES = {"a": "adm_set", "r": "rs_set"}
SEND_PHOTO = "یک عکس بفرستید (یا «انصراف»)."
DOWNLOAD_FAILED = "دریافت عکس از تلگرام نشد؛ دوباره بفرستید."


@dataclass(frozen=True, slots=True)
class ImageKind:
    title: str
    setting: str
    settings_back: str
    prompt: str
    remove_confirm: str


KINDS: dict[str, ImageKind] = {
    "q": ImageKind(
        "🖼 عکس پس‌زمینهٔ QR", QR_BACKGROUND_KEY, "access:qr",
        "عکس پس‌زمینهٔ QR را بفرستید (JPG، PNG یا WebP تا ۵ مگابایت). کد QR وسط آن روی یک کادر سفید قرار می‌گیرد.",
        "عکس پس‌زمینه حذف شود؟ QR بعد از این ساده و بدون پس‌زمینه فرستاده می‌شود.",
    ),
    "p": ImageKind(
        "📷 عکس پروفایل ربات", bot_images.PROFILE_PHOTO_SETTING, "shop:profile",
        "عکس پروفایل ربات را به‌صورت عکس بفرستید (JPG تا ۵ مگابایت). همان لحظه در تلگرام اعمال می‌شود.",
        "عکس پروفایل ربات در تلگرام حذف شود؟",
    ),
}
_SECTION_SUBS = {("access", "qr"): "q", ("shop", "profile"): "p"}


class OwnerImageInput(StatesGroup):
    photo = State()


class ShopImageInput(StatesGroup):
    photo = State()


@dataclass(frozen=True, slots=True)
class Actor:
    audience: str
    shop_id: int | None

    def data(self, kind: str, view: str) -> str:
        return f"{ROOT}:{self.audience}:{kind}:{view}"

    def settings_back(self, kind: str) -> str:
        return f"{'res' if self.audience == 'r' else 'adm'}:st:sub:{KINDS[kind].settings_back}"

    @property
    def input_state(self) -> State:
        return ShopImageInput.photo if self.audience == "r" else OwnerImageInput.photo


def image_rows(sec_id: str, sub_id: str, *, for_reseller: bool) -> list[list[InlineKeyboardButton]]:
    """The image button of a settings subsection that has one."""
    kind = _SECTION_SUBS.get((sec_id, sub_id))
    if kind is None:
        return []
    audience = "r" if for_reseller else "a"
    return [[InlineKeyboardButton(text=KINDS[kind].title, callback_data=f"{ROOT}:{audience}:{kind}:h")]]


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


def home_view(actor: Actor, kind: str, stored: str) -> tuple[str, InlineKeyboardMarkup]:
    image = KINDS[kind]
    status = "تنظیم شده ✅" if stored else "تنظیم نشده"
    rows = [[_button("📤 فرستادن عکس تازه", actor.data(kind, "u"))]]
    if stored:
        rows.append([_button("🗑 حذف عکس", actor.data(kind, "x"))])
    rows.append([kb.back_button(None, actor.settings_back(kind))])
    return f"<b>{html.escape(image.title)}</b>\nوضعیت: {status}", InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_view(actor: Actor, kind: str) -> tuple[str, InlineKeyboardMarkup]:
    rows = [[_button("🗑 بله، حذف شود", actor.data(kind, "X"))], [kb.back_button(None, actor.data(kind, "h"))]]
    return f"⚠️ {html.escape(KINDS[kind].remove_confirm)}", InlineKeyboardMarkup(inline_keyboard=rows)


async def _shop_token(session: AsyncSession, shop_id: int) -> str:
    stored = await session.scalar(select(ResellerProfile.bot_token).where(ResellerProfile.user_id == int(shop_id)))
    return reveal_bot_token(stored) if stored else ""


async def _token(session: AsyncSession, actor: Actor) -> str:
    if actor.shop_id is None:
        return str(current_setup_values().get("BOT_TOKEN") or "")
    return await _shop_token(session, actor.shop_id)


async def save_image(session: AsyncSession, actor: Actor, kind: str, data: bytes | None) -> None:
    """Store (``data``) or remove (None) one image of the actor's own settings."""
    if kind == "q":
        if data is None:
            await bot_images.clear_qr_background(session, shop_id=actor.shop_id)
        else:
            await bot_images.save_qr_background(session, shop_id=actor.shop_id, data=data)
        return
    token = await _token(session, actor)
    await bot_images.update_bot_profile_photo(session, token=token, shop_id=actor.shop_id, data=data)


async def _home(session: AsyncSession, actor: Actor, kind: str) -> tuple[str, InlineKeyboardMarkup]:
    stored = await get_setting(session, KINDS[kind].setting, "", reseller_id=actor.shop_id or 0)
    return home_view(actor, kind, str(stored or "").strip())


async def handle_callback(callback: CallbackQuery, session: AsyncSession, state: FSMContext, actor: Actor) -> None:
    parts = (callback.data or "").split(":")
    kind = parts[2] if len(parts) == 4 else ""
    view = parts[3] if len(parts) == 4 else ""
    if kind not in KINDS or view not in {"h", "u", "x", "X"}:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    if view == "u":
        await callback.answer()
        await state.update_data({_STATE_KEY: kind})
        await ask_text(callback, state, prompt=html.escape(KINDS[kind].prompt), cancel_code=_CANCEL_CODES[actor.audience],
                       fsm_state=actor.input_state, edit=True, return_to=actor.data(kind, "h"))
        return
    try:
        if view == "X":
            await save_image(session, actor, kind, None)
        text, markup = confirm_view(actor, kind) if view == "x" else await _home(session, actor, kind)
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    await callback.answer(feedback.SAVED if view == "X" else None)
    if callback.message:
        await safe_edit_text(callback.message, text, reply_markup=markup)


async def _photo_bytes(bot: Bot, message: Message) -> bytes | None:
    """The sent photo (largest size) or image document, or None when the message carries neither."""
    if message.photo:
        file = message.photo[-1]
    elif message.document and (message.document.mime_type or "").startswith("image/"):
        file = message.document
    else:
        return None
    if int(file.file_size or 0) > bot_images.MAX_IMAGE_BYTES:
        raise ValueError(bot_images.TOO_LARGE)
    buffer = BytesIO()
    await bot.download(file, destination=buffer)
    return buffer.getvalue()


async def handle_photo(message: Message, session: AsyncSession, state: FSMContext, actor: Actor) -> None:
    kind = str((await state.get_data()).get(_STATE_KEY) or "")
    if kind not in KINDS or kb.is_cancel_text(message.text or ""):
        await state.set_state(None)
        await state.update_data({_STATE_KEY: None})
        await message.answer(feedback.CANCELLED)
        return
    try:
        data = await _photo_bytes(message.bot, message)
        if data is None:
            await message.answer(SEND_PHOTO)
            return
        await save_image(session, actor, kind, data)
    except ValueError as exc:
        await message.answer(domain_error_text(exc))
        return
    except TelegramAPIError:
        logger.warning("image download failed kind=%s shop=%s", kind, actor.shop_id, exc_info=True)
        await message.answer(DOWNLOAD_FAILED)
        return
    await state.update_data({_STATE_KEY: None})
    text, markup = await _home(session, actor, kind)
    await finish_text_step(message, state, text=f"{feedback.SAVED_WITH_ICON}\n{text}", inline=markup)


_OWNER = Actor("a", None)


@owner_router.callback_query(F.data.startswith(f"{ROOT}:a:"))
async def owner_images(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    # The owner-principal middleware on this router already admitted the actor.
    await handle_callback(callback, session, state, _OWNER)


@owner_router.message(OwnerImageInput.photo)
async def owner_image_input(message: Message, session: AsyncSession, state: FSMContext) -> None:
    await handle_photo(message, session, state, _OWNER)


async def _shop_actor(
    session: AsyncSession, db_user: BotUser, *, is_reseller_bot: bool, reseller_owner_id: int | None
) -> Actor | None:
    shop_id = await shop_settings_shop_id(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    return Actor("r", shop_id) if shop_id else None


@shop_router.callback_query(F.data.startswith(f"{ROOT}:r:"))
async def shop_images(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    actor = await _shop_actor(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        await callback.answer(feedback.NO_SHOP_SETTINGS_ACCESS, show_alert=True)
        return
    await handle_callback(callback, session, state, actor)


@shop_router.message(ShopImageInput.photo)
async def shop_image_input(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    actor = await _shop_actor(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        await state.set_state(None)
        await message.answer(feedback.NO_SHOP_SETTINGS_ACCESS)
        return
    await handle_photo(message, session, state, actor)
