"""Posts in a tenant's channel that carry its buttons: publish a new post, give an existing post buttons, change
or remove them, and the channel's automatic buttons under every new post.

A channel chooses how its buttons work (``share_links``): links that survive a forward («link», the default), or
buttons that report each tap to the bot, which then opens the same link («tap»). A screen never opens inside the
channel. A post may be scheduled; the worker in ``channel_post_schedule`` sends it when due, with the publishing
options (``PostOptions``: silent, protected, link preview) stored on it. Stored buttons are
validated again for the tenant before every send or edit, so a link permission or a plan that was withdrawn
since is dropped.

Each post is claimed by its insert before Telegram is called: a unique request key for a published post, the
unique channel and message for an existing one. A repeated submit, a double tap or a redelivered channel update
therefore never sends or edits twice. Sending a post is not repeatable, so a send whose outcome is unknown moves
the post to review and is never retried blindly; editing buttons is repeatable, so a failed edit can simply be
tried again. No database transaction stays open while Telegram is called.
"""

from __future__ import annotations

import asyncio
import html
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import (
    BufferedInputFile,
    FSInputFile,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
    ReplyParameters,
)
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChannelPost, ShopChannel
from app.services.broadcast_media import KIND_PHOTO, KIND_VIDEO, delete_upload, stored_path
from app.services.broadcast_queue import clean_platform_text
from app.services.broadcast_schedule import checked_send_after
from app.services.message_buttons import shop_key
from app.services.share_links import MODE_TAP, new_post_token, stored_share_keyboard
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
STATUS_SCHEDULED = "scheduled"
STATUS_CANCELLED = "cancelled"
STATUS_DELETED = "deleted"
STATUS_LABELS = {
    STATUS_SCHEDULED: "زمان‌بندی‌شده",
    STATUS_CANCELLED: "لغو شد",
    STATUS_SENDING: "در حال ارسال",
    STATUS_SENT: "با دکمه",
    STATUS_REVIEW: "نامشخص",
    STATUS_FAILED: "ناموفق",
    STATUS_REMOVED: "دکمه حذف شد",
    STATUS_DELETED: "از کانال حذف شد",
}
ERROR_REJECTED = "rejected"
ERROR_NO_RIGHTS = "no_rights"
ERROR_SLOW_DOWN = "slow_down"
ERROR_UNKNOWN = "unknown"
ERROR_MEDIA_GONE = "media_gone"
ERROR_NO_BOT = "no_bot"
ERROR_SOURCE_GONE = "source_gone"
ERROR_BUTTONS_MISSING = "buttons_missing"
ERROR_DELETE_REFUSED = "delete_refused"
ERROR_MESSAGES = {
    ERROR_DELETE_REFUSED: "حذف خودکار انجام نشد؛ تلگرام اجازهٔ حذف نداد یا در دسترس نبود. پست را دستی حذف کنید",
    ERROR_SOURCE_GONE: "پیام اصلی شما در گفتگوی ربات پاک شده و فوروارد نشد؛ پست را دوباره بسازید",
    ERROR_BUTTONS_MISSING: "پست فوروارد شد ولی دکمه‌ها زیرش نیامدند؛ از «تغییر دکمه‌ها» دوباره بگذارید",
    ERROR_MEDIA_GONE: "فایل عکس یا ویدیوی این پست دیگر پیدا نشد؛ پست را دوباره بسازید",
    ERROR_NO_BOT: "ربات فروشگاه در دسترس نبود؛ پست را دوباره بسازید",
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
# The short message under a forwarded post that carries its buttons, when Telegram will not edit the forward.
# Words, not a lone emoji: Telegram draws a message of one emoji as a large animated sticker.
FORWARD_BUTTONS_TEXT = "🔻 گزینه‌های این پست"
PREVIEW_SHOW = "show"
PREVIEW_OFF = "off"
PREVIEW_ABOVE = "above"
LINK_PREVIEWS = (PREVIEW_SHOW, PREVIEW_OFF, PREVIEW_ABOVE)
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
    """A photo or video for a post: the bot's own file id (sent to it in the bot), bytes from a web upload sent
    now, or a web upload stored for a scheduled post (``file_name``)."""

    kind: str
    file_id: str | None = None
    data: bytes | None = None
    extension: str = ""
    file_name: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in (KIND_PHOTO, KIND_VIDEO):
            raise ValueError("نوع رسانه نامعتبر است")
        if not (self.file_id or self.data or self.file_name):
            raise ValueError("رسانه‌ای انتخاب نشده است")


@dataclass(frozen=True, slots=True)
class PostOptions:
    """How a post goes out: without a notification, protected from forwarding and saving, and how a link preview
    shows (``link_preview`` applies to a text post the bot sends itself)."""

    silent: bool = False
    protect: bool = False
    link_preview: str = PREVIEW_SHOW

    def __post_init__(self) -> None:
        if self.link_preview not in LINK_PREVIEWS:
            raise ValueError("حالت پیش‌نمایش لینک نامعتبر است")


def post_options(post: ChannelPost) -> PostOptions:
    """The options a stored post was published (or scheduled) with; an unknown preview value reads as the default."""
    preview = post.link_preview if post.link_preview in LINK_PREVIEWS else PREVIEW_SHOW
    return PostOptions(silent=bool(post.silent), protect=bool(post.protect_content), link_preview=preview)


def _delivery_options(options: PostOptions) -> dict[str, object]:
    return {"disable_notification": options.silent, "protect_content": options.protect}


def link_preview_options(options: PostOptions) -> LinkPreviewOptions | None:
    """Telegram's link preview settings for a text post, or ``None`` for its default."""
    if options.link_preview == PREVIEW_OFF:
        return LinkPreviewOptions(is_disabled=True)
    if options.link_preview == PREVIEW_ABOVE:
        return LinkPreviewOptions(show_above_text=True)
    return None


def buttons_caption(channel: ShopChannel) -> str:
    """The text of the message that carries a forwarded post's buttons, as Telegram HTML."""
    return html.escape((channel.buttons_caption or "").strip() or FORWARD_BUTTONS_TEXT)


@dataclass(frozen=True, slots=True)
class PublishRequest:
    """A new post: target channel, Telegram HTML text, optional media, validated buttons and a repeat-safe key."""

    channel_id: int
    text: str
    buttons: str | None = None
    media: PostMedia | None = None
    request_key: str | None = None
    created_by: str | None = None
    send_after: datetime | None = None
    # (chat id, message id) of the staff member's own message to forward instead of sending a copy made by the bot.
    forward_from: tuple[int, int] | None = None
    options: PostOptions = PostOptions()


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
    started = post.send_after or post.created_at
    if post.status == STATUS_SENDING and started is not None:
        if (now or datetime.now(timezone.utc)) - started > SENDING_STALE:
            return STATUS_REVIEW
    return post.status


async def channel_markup(
    session: AsyncSession, bot: Bot, *, shop_id: int | None, buttons: str | None, token: str | None,
    tap_post_id: int | None = None,
) -> InlineKeyboardMarkup | None:
    """The stored buttons, checked again for the tenant, as buttons that open ``bot`` (``token``: the post's);
    with ``tap_post_id`` as tap-mode buttons of that post."""
    if not buttons:
        return None
    # Only reads came before: end that transaction so none stays open while getMe may reach Telegram.
    await session.commit()
    me = await bot.me()
    rows = await stored_share_keyboard(
        session, buttons, shop_id=shop_id, bot_username=me.username, token=token, tap_post_id=tap_post_id
    )
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def post_markup(
    session: AsyncSession, bot: Bot, *, channel: ShopChannel, post: ChannelPost, buttons: str | None
) -> InlineKeyboardMarkup | None:
    """``buttons`` for ``post`` in the channel's button mode."""
    tap_id = int(post.id) if channel.button_mode == MODE_TAP else None
    return await channel_markup(
        session, bot, shop_id=_tenant(channel), buttons=buttons, token=post.token, tap_post_id=tap_id
    )


def _tenant(channel: ShopChannel) -> int | None:
    return int(channel.shop_key) or None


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


def _media_source(media: PostMedia, *, shop_id: int | None) -> str | BufferedInputFile | FSInputFile:
    if media.file_id:
        return media.file_id
    if media.data:
        return BufferedInputFile(media.data, filename=f"post.{media.extension or 'bin'}")
    path = stored_path(media.file_name, shop_id=shop_id)
    if path is None:
        raise ValueError(ERROR_MESSAGES[ERROR_MEDIA_GONE])
    return FSInputFile(path)


async def _send_post(
    bot: Bot, chat_id: int, text: str, media: PostMedia | None, markup: InlineKeyboardMarkup | None, *,
    shop_id: int | None, post_opts: PostOptions,
) -> Message:
    options = {"reply_markup": markup, "request_timeout": SEND_TIMEOUT_SECONDS, **_delivery_options(post_opts)}
    if media is None:
        preview = link_preview_options(post_opts)
        extra = {"link_preview_options": preview} if preview is not None else {}
        return await bot.send_message(chat_id, text, parse_mode="HTML", **options, **extra)
    source = _media_source(media, shop_id=shop_id)
    caption = {"caption": text, "parse_mode": "HTML"} if text else {}
    if media.kind == KIND_PHOTO:
        return await bot.send_photo(chat_id, source, **caption, **options)
    return await bot.send_video(chat_id, source, supports_streaming=True, **caption, **options)


def stored_media(post: ChannelPost) -> PostMedia | None:
    """The media a scheduled post keeps until it is sent; ``None`` for a text post or unreadable values."""
    if not post.media_kind or not (post.media_file_id or post.media_file):
        return None
    try:
        return PostMedia(kind=post.media_kind, file_id=post.media_file_id or None, file_name=post.media_file or None)
    except ValueError:
        return None


async def forget_media_file(post: ChannelPost) -> None:
    """Remove a scheduled post's stored upload once it is sent, failed or cancelled."""
    if post.media_file:
        await asyncio.to_thread(delete_upload, post.media_file, shop_id=int(post.shop_key) or None)


async def _claim_publish(session: AsyncSession, post: ChannelPost) -> ChannelPost | None:
    """Insert the post («sending», or «scheduled»); ``None`` when the same request already claimed one."""
    session.add(post)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return None
    return post


async def deliver_post(
    session: AsyncSession, bot: Bot, *, channel: ShopChannel, post: ChannelPost, media: PostMedia | None
) -> ChannelPost:
    """Send a claimed post («sending») to its channel and save the outcome; ``ValueError`` with a safe reason."""
    if post.source_message_id and post.source_chat_id:
        return await _deliver_forward(session, bot, channel=channel, post=post)
    post_id, chat_id = int(post.id), int(channel.chat_id)
    try:
        markup = await post_markup(session, bot, channel=channel, post=post, buttons=post.buttons)
        sent = await _send_post(
            bot, chat_id, post.text, media, markup, shop_id=_tenant(channel), post_opts=post_options(post)
        )
    except ValueError as exc:
        gone = str(exc) == ERROR_MESSAGES[ERROR_MEDIA_GONE]
        await _set_outcome(session, post_id, status=STATUS_FAILED, error=ERROR_MEDIA_GONE if gone else ERROR_REJECTED)
        raise ValueError(str(exc)) from None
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
    finally:
        await forget_media_file(post)
    await _set_outcome(
        session, post_id, status=STATUS_SENT, error=None, message_id=int(sent.message_id), sent_at=datetime.now(timezone.utc),
        media_file=None,
    )
    await session.refresh(post)
    return post


async def buttons_under_forward(
    bot: Bot, chat_id: int, forwarded_id: int, markup: InlineKeyboardMarkup, *, caption: str, protect: bool = False
) -> int | None:
    """Put the buttons on the forwarded post, or, when Telegram will not edit a forward, on a short message
    (``caption``, Telegram HTML) right under it; the id of the message that carries them, or ``None`` when neither
    worked. The short message never notifies: the post itself already did, or was sent silently."""
    reason = await _edit_markup(bot, chat_id, forwarded_id, markup)
    if reason is None:
        return forwarded_id
    logger.info("forwarded channel post %s takes no buttons; adding them underneath", forwarded_id)
    try:
        companion = await bot.send_message(
            chat_id, caption, parse_mode="HTML", reply_markup=markup, request_timeout=SEND_TIMEOUT_SECONDS,
            reply_parameters=ReplyParameters(message_id=forwarded_id, allow_sending_without_reply=True),
            disable_notification=True, protect_content=protect,
        )
    except TelegramAPIError:
        logger.warning("buttons under forwarded channel post %s not sent", forwarded_id, exc_info=True)
        return None
    return int(companion.message_id)


async def _deliver_forward(session: AsyncSession, bot: Bot, *, channel: ShopChannel, post: ChannelPost) -> ChannelPost:
    """Forward the staff member's own message to the channel (it keeps their premium emoji), then add the buttons.

    Only the forward itself is not repeatable: its unknown outcome goes to review. Once it is in the channel the
    post counts as sent, even if its buttons could not be added (staff are told and can add them again).
    """
    post_id, chat_id, options = int(post.id), int(channel.chat_id), post_options(post)
    source = (int(post.source_chat_id), int(post.source_message_id))
    try:
        sent = await bot.forward_message(
            chat_id, from_chat_id=source[0], message_id=source[1],
            request_timeout=SEND_TIMEOUT_SECONDS, **_delivery_options(options),
        )
    except TelegramRetryAfter:
        await _set_outcome(session, post_id, status=STATUS_FAILED, error=ERROR_SLOW_DOWN)
        raise ValueError(ERROR_MESSAGES[ERROR_SLOW_DOWN]) from None
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        code = _forward_error(exc)
        logger.info("channel post %s not forwarded: %s", post_id, exc)
        await _set_outcome(session, post_id, status=STATUS_FAILED, error=code)
        if code == ERROR_NO_RIGHTS:
            await _refresh_rights(session, bot, channel)
        raise ValueError(ERROR_MESSAGES[code]) from None
    except Exception:
        logger.warning("channel post %s: unknown forward outcome", post_id, exc_info=True)
        await _set_outcome(session, post_id, status=STATUS_REVIEW, error=ERROR_UNKNOWN)
        raise ValueError(ERROR_MESSAGES[ERROR_UNKNOWN]) from None
    forwarded_id = int(sent.message_id)
    values: dict[str, object] = {
        "status": STATUS_SENT, "error": None, "message_id": forwarded_id, "sent_at": datetime.now(timezone.utc),
    }
    await _set_outcome(session, post_id, **values)
    await _drop_forwarded_source(bot, post_id, source)
    markup = await post_markup(session, bot, channel=channel, post=post, buttons=post.buttons) if post.buttons else None
    if markup is not None:
        holder = await buttons_under_forward(
            bot, chat_id, forwarded_id, markup, caption=buttons_caption(channel), protect=options.protect
        )
        extra = {"buttons_message_id": holder} if holder is not None else {"error": ERROR_BUTTONS_MISSING}
        await _set_outcome(session, post_id, **extra)
    await session.refresh(post)
    return post


async def _drop_forwarded_source(bot: Bot, post_id: int, source: tuple[int, int]) -> None:
    """The staff member's message in the bot chat stayed only to be forwarded; once it is in the channel it goes.

    Runs after the outcome is saved, also for a scheduled post the job sends later. Best effort: Telegram
    refuses to delete a private message older than 48 hours, and then it merely stays in the chat.
    """
    try:
        await bot.delete_message(source[0], source[1])
    except TelegramAPIError:
        logger.debug("forwarded channel post %s: source message not deleted", post_id, exc_info=True)


def _forward_error(exc: TelegramBadRequest | TelegramForbiddenError) -> str:
    description = str(getattr(exc, "message", "") or exc).lower()
    if "message to forward not found" in description or "message_id_invalid" in description:
        return ERROR_SOURCE_GONE
    return _error_code(exc)


async def publish_post(session: AsyncSession, bot: Bot, *, shop_id: int | None, request: PublishRequest) -> ChannelPost:
    """Publish a new post with its buttons in one of the tenant's channels, now or at ``request.send_after``;
    repeat-safe by ``request_key``.

    Raises ``ValueError`` with a safe reason when the post was not published (or may have been).
    """
    key = _request_key(request.request_key, shop_id=shop_id)
    existing = await session.scalar(select(ChannelPost).where(ChannelPost.request_key == key))
    if existing is not None:
        return existing
    channel = require_right(await get_channel(session, shop_id, request.channel_id), post=True)
    send_after = checked_send_after(request.send_after)
    token = new_post_token()
    # Built once before the claim, so a post whose buttons cannot be made is refused before anything is stored.
    probe = await channel_markup(session, bot, shop_id=shop_id, buttons=request.buttons, token=token)
    media = request.media
    post = ChannelPost(
        shop_key=shop_key(shop_id), channel_id=int(channel.id), kind=KIND_PUBLISHED, token=token, text=request.text,
        media_kind=media.kind if media else None, media_file_id=media.file_id if media else None,
        media_file=media.file_name if media else None, buttons=request.buttons if probe else None,
        button_mode=channel.button_mode, status=STATUS_SCHEDULED if send_after else STATUS_SENDING,
        send_after=send_after, request_key=key, created_by=(request.created_by or "")[:128] or None,
        source_chat_id=request.forward_from[0] if request.forward_from else None,
        source_message_id=request.forward_from[1] if request.forward_from else None,
        silent=request.options.silent, protect_content=request.options.protect,
        link_preview=request.options.link_preview,
    )
    claimed = await _claim_publish(session, post)
    if claimed is None:
        again = await session.scalar(select(ChannelPost).where(ChannelPost.request_key == key))
        if again is None:
            raise ValueError(ERROR_MESSAGES[ERROR_UNKNOWN])
        return again
    if send_after is not None:
        return claimed
    return await deliver_post(session, bot, channel=channel, post=claimed, media=media)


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
    session: AsyncSession, bot: Bot, *, channel: ShopChannel, post: ChannelPost, buttons: str | None, fresh: bool
) -> ChannelPost:
    """Show ``buttons`` (or none) under the post's message and save the outcome; ``ValueError`` when not done."""
    markup = await post_markup(session, bot, channel=channel, post=post, buttons=buttons) if buttons else None
    if buttons and markup is None:
        raise ValueError(NO_BUTTONS)
    reason = await _edit_markup(bot, int(channel.chat_id), int(post.buttons_message_id or post.message_id or 0), markup)
    if reason is not None:
        if fresh:
            await _set_outcome(session, int(post.id), status=STATUS_FAILED, error=ERROR_REJECTED)
        if reason == EDIT_REJECTED:
            await _refresh_rights(session, bot, channel)
        raise ValueError(reason)
    now = datetime.now(timezone.utc)
    values: dict[str, object] = {"buttons": buttons if markup else None, "error": None, "button_mode": channel.button_mode}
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
    return await _apply_buttons(session, bot, channel=channel, post=post, buttons=buttons, fresh=fresh)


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
    if not post.message_id or post.status == STATUS_DELETED:
        raise ValueError(NO_MESSAGE)
    channel = require_right(await get_channel(session, shop_id, int(post.channel_id)), edit=True)
    return await _apply_buttons(session, bot, channel=channel, post=post, buttons=buttons, fresh=False)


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
        return await _apply_buttons(session, bot, channel=channel, post=post, buttons=channel.auto_buttons, fresh=True
        )
    except ValueError:
        logger.info("automatic buttons not added to post %s of channel %s", message.message_id, channel.id)
        return None
