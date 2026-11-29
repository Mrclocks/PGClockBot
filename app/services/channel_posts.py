"""Posts in a tenant's channel that carry its buttons: publish a new post, give an existing post buttons, change
or remove them, and the channel's automatic buttons under every new post.

Buttons in a channel are always links (``share_links``): a callback button would open the screen inside the
channel for every member, and Telegram drops callback buttons when a post is forwarded. Stored buttons are
validated again for the tenant before every send or edit, so a link permission or a plan that was withdrawn
since is dropped.

Each post is claimed by its insert before Telegram is called: a unique request key for a published post, the
unique channel and message for an existing one. A repeated submit, a double tap or a redelivered channel update
therefore never sends or edits twice. Sending a post is not repeatable, so a send whose outcome is unknown moves
the post to review and is never retried blindly; editing buttons is repeatable, so a failed edit can simply be
tried again. No database transaction stays open while Telegram is called.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import BufferedInputFile, InlineKeyboardMarkup, Message
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChannelPost, ShopChannel
from app.services.broadcast_media import KIND_PHOTO, KIND_VIDEO
from app.services.broadcast_queue import clean_platform_text
from app.services.message_buttons import shop_key
from app.services.share_links import new_post_token, stored_share_keyboard
from app.services.shop_channels import (
    channel_for_chat,
    get_channel,
    read_bot_rights,
    require_right,
    STATUS_ACTIVE,
)

logger = logging.getLogger(__name__)

KIND_PUBLISHED = "published"
KIND_ATTACHED = "attached"
KIND_AUTO = "auto"
KIND_LABELS = {KIND_PUBLISHED: "پست ربات", KIND_ATTACHED: "پست موجود", KIND_AUTO: "دکمهٔ خودکار"}
STATUS_SENDING = "sending"
STATUS_SENT = "sent"
STATUS_REVIEW = "review"
STATUS_FAILED = "failed"
STATUS_REMOVED = "removed"
STATUS_LABELS = {
    STATUS_SENDING: "در حال ارسال",
    STATUS_SENT: "با دکمه",
    STATUS_REVIEW: "نامشخص",
    STATUS_FAILED: "ناموفق",
    STATUS_REMOVED: "دکمه حذف شد",
}
ERROR_REJECTED = "rejected"
ERROR_NO_RIGHTS = "no_rights"
ERROR_SLOW_DOWN = "slow_down"
ERROR_UNKNOWN = "unknown"
ERROR_MESSAGES = {
    ERROR_REJECTED: "تلگرام پست را نپذیرفت؛ متن، لینک‌ها و دکمه‌ها را بررسی کنید",
    ERROR_NO_RIGHTS: "ربات دسترسی لازم در کانال را ندارد؛ دسترسی ادمین ربات را بررسی کنید",
    ERROR_SLOW_DOWN: "تلگرام کمی صبر خواست؛ چند ثانیه بعد دوباره امتحان کنید",
    ERROR_UNKNOWN: "معلوم نیست تلگرام پست را منتشر کرد یا نه؛ پیش از انتشار دوباره، کانال را نگاه کنید",
}
EDIT_REJECTED = "پست پیدا نشد یا ربات نمی‌تواند دکمه‌هایش را عوض کند؛ لینک پست و دسترسی ویرایش ربات را بررسی کنید"
EDIT_NOT_DONE = "دکمه‌ها عوض نشدند؛ چند لحظه بعد دوباره امتحان کنید"
NO_BUTTONS = "دست‌کم یک دکمه انتخاب کنید"
NOT_FOUND = "پست پیدا نشد"
NO_MESSAGE = "این پست در کانال منتشر نشده است"
SEND_TIMEOUT_SECONDS = 20
# A post still «sending» after this long was left by a crash mid-send: its outcome is unknown.
SENDING_STALE = timedelta(minutes=2)
HISTORY_LIMIT = 40
SNIPPET_MAX = 500
REQUEST_KEY_HEX = 32
MESSAGE_ID_MAX = 2**53
# Content Telegram lets a bot put buttons under; service messages (pins, title changes) and albums are skipped.
AUTO_CONTENT_TYPES = frozenset({"text", "photo", "video", "animation", "document", "audio", "voice"})
_NOT_MODIFIED = "message is not modified"
_RIGHTS_FRAGMENTS = ("not enough rights", "chat_admin_required", "have no rights", "need administrator rights")


@dataclass(frozen=True, slots=True)
class PostMedia:
    """A photo or video for a new post: the bot's own file id (sent to it in the bot) or bytes from a web upload."""

    kind: str
    file_id: str | None = None
    data: bytes | None = None
    extension: str = ""

    def __post_init__(self) -> None:
        if self.kind not in (KIND_PHOTO, KIND_VIDEO):
            raise ValueError("نوع رسانه نامعتبر است")
        if not (self.file_id or self.data):
            raise ValueError("رسانه‌ای انتخاب نشده است")


@dataclass(frozen=True, slots=True)
class PublishRequest:
    """A new post: target channel, Telegram HTML text, optional media, validated buttons and a repeat-safe key."""

    channel_id: int
    text: str
    buttons: str | None = None
    media: PostMedia | None = None
    request_key: str | None = None
    created_by: str | None = None


def new_request_key() -> str:
    return secrets.token_hex(REQUEST_KEY_HEX // 2)


def _request_key(raw: object, *, shop_id: int | None) -> str:
    """A tenant-scoped key: one tenant's key can never match another tenant's post."""
    token = str(raw or "").strip().lower()
    if len(token) != REQUEST_KEY_HEX or any(c not in "0123456789abcdef" for c in token):
        token = new_request_key()
    return f"ch-{shop_key(shop_id)}-{token}"


def clean_post_text(raw: object, *, with_media: bool) -> str:
    """Post text as Telegram HTML it accepts (premium emoji kept as ``<tg-emoji>``); ``ValueError`` when invalid."""
    return clean_platform_text(str(raw or ""), with_media=with_media)


def checked_message_id(raw: object) -> int:
    if isinstance(raw, bool):
        raise ValueError(NOT_FOUND)
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        raise ValueError(NOT_FOUND) from None
    if not 0 < value < MESSAGE_ID_MAX:
        raise ValueError(NOT_FOUND)
    return value


def effective_status(post: ChannelPost, *, now: datetime | None = None) -> str:
    """The status to show: a send left unfinished by a crash reads as unknown."""
    created = post.created_at
    if post.status == STATUS_SENDING and created is not None:
        if (now or datetime.now(timezone.utc)) - created > SENDING_STALE:
            return STATUS_REVIEW
    return post.status


async def channel_markup(
    session: AsyncSession, bot: Bot, *, shop_id: int | None, buttons: str | None, token: str | None
) -> InlineKeyboardMarkup | None:
    """The stored buttons, checked again for the tenant, as link buttons that open ``bot`` (``token``: the post's)."""
    if not buttons:
        return None
    # Only reads came before: end that transaction so none stays open while getMe may reach Telegram.
    await session.commit()
    me = await bot.me()
    rows = await stored_share_keyboard(session, buttons, shop_id=shop_id, bot_username=me.username, token=token)
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def _error_code(exc: TelegramBadRequest | TelegramForbiddenError) -> str:
    description = str(getattr(exc, "message", "") or exc).lower()
    if isinstance(exc, TelegramForbiddenError) or any(f in description for f in _RIGHTS_FRAGMENTS):
        return ERROR_NO_RIGHTS
    return ERROR_REJECTED


async def _set_outcome(session: AsyncSession, post_id: int, **values: object) -> None:
    await session.execute(
        update(ChannelPost).where(ChannelPost.id == int(post_id)).values(**values).execution_options(synchronize_session=False)
    )
    await session.commit()


async def _refresh_rights(session: AsyncSession, bot: Bot, channel: ShopChannel) -> None:
    """After Telegram refused for lack of rights, save the bot's rights as they are now (best effort)."""
    try:
        rights = await read_bot_rights(bot, int(channel.chat_id))
    except Exception:
        logger.warning("channel %s rights not re-read", channel.id, exc_info=True)
        return
    values: dict[str, object] = {"can_post": rights.can_post, "can_edit": rights.can_edit}
    if not rights.is_admin:
        values["status"] = "inactive"
    await session.execute(
        update(ShopChannel).where(ShopChannel.id == int(channel.id)).values(**values).execution_options(synchronize_session=False)
    )
    await session.commit()


async def _send_post(bot: Bot, chat_id: int, request: PublishRequest, markup: InlineKeyboardMarkup | None) -> Message:
    options = {"reply_markup": markup, "request_timeout": SEND_TIMEOUT_SECONDS}
    media = request.media
    if media is None:
        return await bot.send_message(chat_id, request.text, parse_mode="HTML", **options)
    source = media.file_id or BufferedInputFile(media.data or b"", filename=f"post.{media.extension or 'bin'}")
    caption = {"caption": request.text, "parse_mode": "HTML"} if request.text else {}
    if media.kind == KIND_PHOTO:
        return await bot.send_photo(chat_id, source, **caption, **options)
    return await bot.send_video(chat_id, source, supports_streaming=True, **caption, **options)


async def _claim_publish(session: AsyncSession, post: ChannelPost) -> ChannelPost | None:
    """Insert the post as «sending»; ``None`` when the same request already claimed one."""
    session.add(post)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return None
    return post


async def publish_post(session: AsyncSession, bot: Bot, *, shop_id: int | None, request: PublishRequest) -> ChannelPost:
    """Publish a new post with its buttons in one of the tenant's channels; repeat-safe by ``request_key``.

    Raises ``ValueError`` with a safe reason when the post was not published (or may have been).
    """
    key = _request_key(request.request_key, shop_id=shop_id)
    existing = await session.scalar(select(ChannelPost).where(ChannelPost.request_key == key))
    if existing is not None:
        return existing
    channel = require_right(await get_channel(session, shop_id, request.channel_id), post=True)
    token = new_post_token()
    markup = await channel_markup(session, bot, shop_id=shop_id, buttons=request.buttons, token=token)
    post = ChannelPost(
        shop_key=shop_key(shop_id), channel_id=int(channel.id), kind=KIND_PUBLISHED, token=token, text=request.text,
        media_kind=request.media.kind if request.media else None, buttons=request.buttons if markup else None,
        status=STATUS_SENDING, request_key=key, created_by=(request.created_by or "")[:128] or None,
    )
    claimed = await _claim_publish(session, post)
    if claimed is None:
        again = await session.scalar(select(ChannelPost).where(ChannelPost.request_key == key))
        if again is None:
            raise ValueError(ERROR_MESSAGES[ERROR_UNKNOWN])
        return again
    post_id, chat_id = int(claimed.id), int(channel.chat_id)
    try:
        sent = await _send_post(bot, chat_id, request, markup)
    except TelegramRetryAfter:
        await _set_outcome(session, post_id, status=STATUS_FAILED, error=ERROR_SLOW_DOWN)
        raise ValueError(ERROR_MESSAGES[ERROR_SLOW_DOWN]) from None
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        code = _error_code(exc)
        logger.info("channel post %s refused: %s", post_id, exc)
        await _set_outcome(session, post_id, status=STATUS_FAILED, error=code)
        if code == ERROR_NO_RIGHTS:
            await _refresh_rights(session, bot, channel)
        raise ValueError(ERROR_MESSAGES[code]) from None
    except Exception:
        # The post may be in the channel already: never send it again blindly.
        logger.warning("channel post %s: unknown outcome", post_id, exc_info=True)
        await _set_outcome(session, post_id, status=STATUS_REVIEW, error=ERROR_UNKNOWN)
        raise ValueError(ERROR_MESSAGES[ERROR_UNKNOWN]) from None
    await _set_outcome(
        session, post_id, status=STATUS_SENT, error=None, message_id=int(sent.message_id), sent_at=datetime.now(timezone.utc)
    )
    await session.refresh(claimed)
    return claimed


async def _post_for_message(session: AsyncSession, channel: ShopChannel, message_id: int) -> ChannelPost | None:
    return await session.scalar(
        select(ChannelPost).where(ChannelPost.channel_id == int(channel.id), ChannelPost.message_id == int(message_id))
    )


async def _claim_message(
    session: AsyncSession, channel: ShopChannel, message_id: int, *, kind: str, text: str, created_by: str | None
) -> tuple[ChannelPost, bool]:
    """The post row of an existing channel message, inserted when new; (row, inserted)."""
    found = await _post_for_message(session, channel, message_id)
    if found is not None:
        return found, False
    post = ChannelPost(
        shop_key=int(channel.shop_key), channel_id=int(channel.id), kind=kind, message_id=int(message_id),
        token=new_post_token(), text=(text or "")[:SNIPPET_MAX], status=STATUS_SENDING,
        created_by=(created_by or "")[:128] or None,
    )
    session.add(post)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        again = await _post_for_message(session, channel, message_id)
        if again is None:
            raise ValueError(EDIT_NOT_DONE) from None
        return again, False
    return post, True


async def _edit_markup(bot: Bot, chat_id: int, message_id: int, markup: InlineKeyboardMarkup | None) -> str | None:
    """None when the post shows ``markup`` now, else the safe reason it does not."""
    try:
        await bot.edit_message_reply_markup(
            chat_id=chat_id, message_id=message_id, reply_markup=markup, request_timeout=SEND_TIMEOUT_SECONDS
        )
    except TelegramBadRequest as exc:
        if _NOT_MODIFIED in str(getattr(exc, "message", "") or exc).lower():
            return None
        logger.info("channel post edit refused chat=%s message=%s: %s", chat_id, message_id, exc)
        return EDIT_REJECTED
    except TelegramForbiddenError:
        logger.info("channel post edit forbidden chat=%s", chat_id, exc_info=True)
        return EDIT_REJECTED
    except TelegramRetryAfter:
        return ERROR_MESSAGES[ERROR_SLOW_DOWN]
    except Exception:
        # Editing buttons can be repeated safely, so staff are asked to try again.
        logger.warning("channel post edit failed chat=%s message=%s", chat_id, message_id, exc_info=True)
        return EDIT_NOT_DONE
    return None


async def _apply_buttons(
    session: AsyncSession, bot: Bot, *, shop_id: int | None, channel: ShopChannel, post: ChannelPost, buttons: str | None,
    fresh: bool,
) -> ChannelPost:
    """Show ``buttons`` (or none) under the post's message and save the outcome; ``ValueError`` when not done."""
    markup = await channel_markup(session, bot, shop_id=shop_id, buttons=buttons, token=post.token) if buttons else None
    if buttons and markup is None:
        raise ValueError(NO_BUTTONS)
    reason = await _edit_markup(bot, int(channel.chat_id), int(post.message_id or 0), markup)
    if reason is not None:
        if fresh:
            await _set_outcome(session, int(post.id), status=STATUS_FAILED, error=ERROR_REJECTED)
        if reason == EDIT_REJECTED:
            await _refresh_rights(session, bot, channel)
        raise ValueError(reason)
    now = datetime.now(timezone.utc)
    values: dict[str, object] = {"buttons": buttons if markup else None, "error": None}
    values["status"] = STATUS_SENT if markup else STATUS_REMOVED
    if post.sent_at is None:
        values["sent_at"] = now
    await _set_outcome(session, int(post.id), **values)
    await session.refresh(post)
    return post


async def attach_buttons(
    session: AsyncSession, bot: Bot, *, shop_id: int | None, channel_id: int, message_id: object, buttons: str | None,
    text: str = "", created_by: str | None = None,
) -> ChannelPost:
    """Put the tenant's buttons under a post already in one of its channels (replacing that post's buttons)."""
    if not buttons:
        raise ValueError(NO_BUTTONS)
    channel = require_right(await get_channel(session, shop_id, channel_id), edit=True)
    post, fresh = await _claim_message(
        session, channel, checked_message_id(message_id), kind=KIND_ATTACHED, text=text, created_by=created_by
    )
    return await _apply_buttons(session, bot, shop_id=shop_id, channel=channel, post=post, buttons=buttons, fresh=fresh)


async def get_post(session: AsyncSession, shop_id: int | None, post_id: int) -> ChannelPost | None:
    """One of the tenant's posts; another tenant's reads as missing."""
    return await session.scalar(
        select(ChannelPost).where(ChannelPost.id == int(post_id), ChannelPost.shop_key == shop_key(shop_id))
    )


async def change_post_buttons(
    session: AsyncSession, bot: Bot, *, shop_id: int | None, post_id: int, buttons: str | None
) -> ChannelPost:
    """New buttons for one of the tenant's posts in the channel; ``None`` removes them."""
    post = await get_post(session, shop_id, post_id)
    if post is None:
        raise ValueError(NOT_FOUND)
    if not post.message_id:
        raise ValueError(NO_MESSAGE)
    channel = require_right(await get_channel(session, shop_id, int(post.channel_id)), edit=True)
    return await _apply_buttons(session, bot, shop_id=shop_id, channel=channel, post=post, buttons=buttons, fresh=False)


def takes_auto_buttons(message: Message) -> bool:
    """A new channel post the automatic buttons may go under: content, not an album part, no buttons of its own."""
    return (
        message.content_type in AUTO_CONTENT_TYPES
        and not message.media_group_id
        and message.reply_markup is None
    )


async def add_auto_buttons(session: AsyncSession, bot: Bot, *, shop_id: int | None, message: Message) -> ChannelPost | None:
    """Give a new post the channel's automatic buttons once; ``None`` when the channel does not want them."""
    if not takes_auto_buttons(message):
        return None
    channel = await channel_for_chat(session, shop_id, int(message.chat.id))
    if channel is None or channel.status != STATUS_ACTIVE or not channel.auto_enabled or not channel.can_edit:
        return None
    if not channel.auto_buttons:
        return None
    snippet = message.text or message.caption or ""
    post, fresh = await _claim_message(session, channel, int(message.message_id), kind=KIND_AUTO, text=snippet, created_by=None)
    if not fresh:
        return None
    try:
        return await _apply_buttons(
            session, bot, shop_id=shop_id, channel=channel, post=post, buttons=channel.auto_buttons, fresh=True
        )
    except ValueError:
        logger.info("automatic buttons not added to post %s of channel %s", message.message_id, channel.id)
        return None
