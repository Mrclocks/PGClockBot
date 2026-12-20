"""What staff do with a post once it is in the channel: change its text, remove it now or at a set time, and pin it.

Only a post the bot published itself can be edited or removed: the bot is its author, so Telegram lets it change
or delete it. A forwarded post keeps the staff member's own text, which the bot cannot edit; it can still be
removed, together with the message that carries its buttons. Pinning works for every post the bot has in its
records, because in a channel it needs only the right to edit messages.

Editing, pinning and deleting are all safe to repeat, so a failed call is reported and can simply be tried again.
A removal is still claimed first (``UPDATE … WHERE status = :expected``): two taps, or a tap and the timed
removal, never race, and a removal Telegram refused puts the post back as it was. No database transaction stays
open while Telegram is called.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardMarkup
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import ChannelPost, ShopChannel
from app.services.channel_posts import (
    ERROR_DELETE_REFUSED,
    ERROR_MESSAGES,
    ERROR_SLOW_DOWN,
    KIND_PUBLISHED,
    NOT_FOUND,
    SEND_TIMEOUT_SECONDS,
    STATUS_DELETED,
    STATUS_REMOVED,
    STATUS_SCHEDULED,
    STATUS_SENT,
    channel_markup,
    clean_post_text,
    get_post,
    link_preview_options,
    post_options,
)
from app.services.message_buttons import shop_key
from app.services.share_links import MODE_TAP
from app.services.shop_channels import get_channel, require_right

logger = logging.getLogger(__name__)

BotOpener = Callable[[AsyncSession, int | None], AbstractAsyncContextManager[Bot | None]]
# Statuses of a post that is in the channel now.
IN_CHANNEL = (STATUS_SENT, STATUS_REMOVED)
DELETE_BATCH = 20
DELETE_AFTER_MAX = timedelta(days=30)
NOT_OWN = "فقط پستی که خود ربات منتشر کرده ویرایش یا حذف می‌شود"
FORWARDED = "متن پست فورواردشده را ربات نمی‌تواند عوض کند؛ پست را حذف کنید و دوباره بسازید"
NOT_IN_CHANNEL = "این پست دیگر در کانال نیست"
EDIT_REFUSED = "تلگرام ویرایش را نپذیرفت؛ متن و دسترسی ویرایش ربات را بررسی کنید"
DELETE_REFUSED = "تلگرام اجازهٔ حذف نداد؛ دسترسی ربات در کانال را بررسی کنید یا پست را دستی حذف کنید"
PIN_REFUSED = "تلگرام سنجاق را نپذیرفت؛ دسترسی ویرایش ربات در کانال را بررسی کنید"
TRY_AGAIN = "پاسخ تلگرام نرسید؛ چند لحظه بعد دوباره امتحان کنید"
BAD_TIME = "زمان حذف باید بعد از انتشار و حداکثر ۳۰ روز دیگر باشد"
_NOT_MODIFIED = "message is not modified"
_ALREADY_GONE = ("message to delete not found", "message_id_invalid")


def is_own_post(post: ChannelPost) -> bool:
    """A post the bot published and still has in the channel."""
    return post.kind == KIND_PUBLISHED and bool(post.message_id) and post.status in IN_CHANNEL


def can_edit_text(post: ChannelPost) -> bool:
    """The bot wrote this post itself (not a forward), so its text or caption can be changed."""
    return is_own_post(post) and not post.source_message_id


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _reason(exc: BaseException) -> str:
    return str(getattr(exc, "message", "") or exc).lower()


async def _own_post(session: AsyncSession, shop_id: int | None, post_id: int) -> ChannelPost:
    post = await get_post(session, shop_id, post_id)
    if post is None:
        raise ValueError(NOT_FOUND)
    if post.kind != KIND_PUBLISHED:
        raise ValueError(NOT_OWN)
    return post


async def _post_channel(session: AsyncSession, shop_id: int | None, post: ChannelPost, *, edit: bool) -> ShopChannel:
    return require_right(await get_channel(session, shop_id, int(post.channel_id)), edit=edit)


async def edit_post_text(
    session: AsyncSession, bot: Bot, *, shop_id: int | None, post_id: int, text: str
) -> ChannelPost:
    """Replace the text (or a media post's caption) of one of the tenant's own posts, keeping its buttons."""
    post = await _own_post(session, shop_id, post_id)
    if not can_edit_text(post):
        raise ValueError(FORWARDED if post.source_message_id else NOT_IN_CHANNEL)
    body = clean_post_text(text, with_media=bool(post.media_kind))
    channel = await _post_channel(session, shop_id, post, edit=True)
    tap_id = int(post.id) if post.button_mode == MODE_TAP else None
    markup = await channel_markup(
        session, bot, shop_id=shop_id, buttons=post.buttons, token=post.token, tap_post_id=tap_id
    )
    await _send_edit(bot, int(channel.chat_id), post, body, markup)
    await session.execute(
        update(ChannelPost).where(ChannelPost.id == int(post.id)).values(text=body)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    await session.refresh(post)
    return post


async def _send_edit(
    bot: Bot, chat_id: int, post: ChannelPost, body: str, markup: InlineKeyboardMarkup | None
) -> None:
    # Telegram drops a message's buttons on an edit that does not repeat them, so the markup is always sent.
    target = {"chat_id": chat_id, "message_id": int(post.message_id), "reply_markup": markup,
              "parse_mode": "HTML", "request_timeout": SEND_TIMEOUT_SECONDS}
    try:
        if post.media_kind:
            await bot.edit_message_caption(caption=body, **target)
        else:
            preview = link_preview_options(post_options(post))
            await bot.edit_message_text(text=body, **target, **({"link_preview_options": preview} if preview else {}))
    except TelegramBadRequest as exc:
        if _NOT_MODIFIED in _reason(exc):
            return
        logger.info("channel post %s edit refused: %s", post.id, exc)
        raise ValueError(EDIT_REFUSED) from None
    except TelegramForbiddenError:
        raise ValueError(EDIT_REFUSED) from None
    except TelegramRetryAfter:
        raise ValueError(ERROR_MESSAGES[ERROR_SLOW_DOWN]) from None
    except Exception:
        logger.warning("channel post %s edit failed", post.id, exc_info=True)
        raise ValueError(TRY_AGAIN) from None


async def _claim_removal(session: AsyncSession, post: ChannelPost, *, due_by: datetime | None = None) -> bool:
    """Mark a post in the channel as removed before Telegram is asked; False when someone else got there first."""
    clauses = [ChannelPost.id == int(post.id), ChannelPost.status == post.status]
    if due_by is not None:
        clauses.append(ChannelPost.delete_after <= due_by)
    result = await session.execute(
        update(ChannelPost).where(*clauses).values(status=STATUS_DELETED, delete_after=None, pinned=False)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return bool(result.rowcount)


async def _restore(session: AsyncSession, post_id: int, status: str, *, error: str | None = None) -> None:
    values: dict[str, object] = {"status": status}
    if error is not None:
        values["error"] = error
    await session.execute(
        update(ChannelPost).where(ChannelPost.id == int(post_id), ChannelPost.status == STATUS_DELETED).values(**values)
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def _delete_messages(bot: Bot, chat_id: int, message_ids: list[int]) -> str | None:
    """None when the messages are gone (also when they already were), else the safe reason they are not."""
    try:
        await bot.delete_messages(chat_id=chat_id, message_ids=message_ids, request_timeout=SEND_TIMEOUT_SECONDS)
    except TelegramBadRequest as exc:
        if any(fragment in _reason(exc) for fragment in _ALREADY_GONE):
            return None
        logger.info("channel messages %s not deleted: %s", message_ids, exc)
        return DELETE_REFUSED
    except TelegramForbiddenError:
        return DELETE_REFUSED
    except TelegramRetryAfter:
        return ERROR_MESSAGES[ERROR_SLOW_DOWN]
    except Exception:
        # Deleting can be repeated safely; the post is put back so it can be tried again.
        logger.warning("channel messages %s: delete failed", message_ids, exc_info=True)
        return TRY_AGAIN
    return None


def _message_ids(post: ChannelPost) -> list[int]:
    ids = [int(post.message_id)]
    if post.buttons_message_id and int(post.buttons_message_id) not in ids:
        ids.append(int(post.buttons_message_id))
    return ids


async def _remove(session: AsyncSession, bot: Bot, channel: ShopChannel, post: ChannelPost, *, due_by: datetime | None) -> str | None:
    """Claim and delete one post with the message carrying its buttons; None when done, else why not."""
    previous = post.status
    if not await _claim_removal(session, post, due_by=due_by):
        return NOT_IN_CHANNEL
    reason = await _delete_messages(bot, int(channel.chat_id), _message_ids(post))
    if reason is not None:
        await _restore(session, int(post.id), previous, error=ERROR_DELETE_REFUSED if due_by is not None else None)
    return reason


async def delete_post(session: AsyncSession, bot: Bot, *, shop_id: int | None, post_id: int) -> ChannelPost:
    """Remove one of the tenant's own posts from the channel now; ``ValueError`` with a safe reason when not done."""
    post = await _own_post(session, shop_id, post_id)
    if not is_own_post(post):
        raise ValueError(NOT_IN_CHANNEL)
    channel = await _post_channel(session, shop_id, post, edit=False)
    reason = await _remove(session, bot, channel, post, due_by=None)
    if reason is not None:
        raise ValueError(reason)
    await session.refresh(post)
    return post


def checked_delete_after(post: ChannelPost, moment: datetime, *, now: datetime | None = None) -> datetime:
    """``moment`` as an aware UTC time after the post goes out and at most ``DELETE_AFTER_MAX`` away."""
    if moment.tzinfo is None:
        raise ValueError(BAD_TIME)
    now = now or _now()
    moment = moment.astimezone(timezone.utc)
    earliest = max(now, post.send_after) if post.status == STATUS_SCHEDULED and post.send_after else now
    if moment <= earliest or moment > now + DELETE_AFTER_MAX:
        raise ValueError(BAD_TIME)
    return moment


async def set_delete_after(
    session: AsyncSession, *, shop_id: int | None, post_id: int, moment: datetime | None
) -> ChannelPost:
    """Set (or with ``None`` cancel) when the bot removes one of the tenant's own posts from the channel."""
    post = await _own_post(session, shop_id, post_id)
    if post.status not in (*IN_CHANNEL, STATUS_SCHEDULED):
        raise ValueError(NOT_IN_CHANNEL)
    value = checked_delete_after(post, moment) if moment is not None else None
    result = await session.execute(
        update(ChannelPost)
        .where(ChannelPost.id == int(post.id), ChannelPost.shop_key == shop_key(shop_id),
               ChannelPost.status.in_((*IN_CHANNEL, STATUS_SCHEDULED)))
        .values(delete_after=value, error=None)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    if not result.rowcount:
        raise ValueError(NOT_IN_CHANNEL)
    await session.refresh(post)
    return post


async def set_pinned(session: AsyncSession, bot: Bot, *, shop_id: int | None, post_id: int, pinned: bool) -> ChannelPost:
    """Pin or unpin one of the tenant's posts in its channel."""
    post = await get_post(session, shop_id, post_id)
    if post is None:
        raise ValueError(NOT_FOUND)
    if not post.message_id or post.status == STATUS_DELETED:
        raise ValueError(NOT_IN_CHANNEL)
    channel = await _post_channel(session, shop_id, post, edit=True)
    chat_id, message_id = int(channel.chat_id), int(post.message_id)
    await session.commit()
    try:
        if pinned:
            await bot.pin_chat_message(chat_id=chat_id, message_id=message_id, disable_notification=True,
                                       request_timeout=SEND_TIMEOUT_SECONDS)
        else:
            await bot.unpin_chat_message(chat_id=chat_id, message_id=message_id, request_timeout=SEND_TIMEOUT_SECONDS)
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        logger.info("channel post %s pin refused: %s", post.id, exc)
        raise ValueError(PIN_REFUSED) from None
    except TelegramRetryAfter:
        raise ValueError(ERROR_MESSAGES[ERROR_SLOW_DOWN]) from None
    except Exception:
        logger.warning("channel post %s pin failed", post.id, exc_info=True)
        raise ValueError(TRY_AGAIN) from None
    await session.execute(
        update(ChannelPost).where(ChannelPost.id == int(post.id)).values(pinned=pinned)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    await session.refresh(post)
    return post


async def due_removal_ids(session: AsyncSession, *, now: datetime, limit: int = DELETE_BATCH) -> list[int]:
    rows = await session.scalars(
        select(ChannelPost.id)
        .where(ChannelPost.delete_after <= now, ChannelPost.status.in_(IN_CHANNEL))
        .order_by(ChannelPost.delete_after, ChannelPost.id)
        .limit(limit)
    )
    return [int(post_id) for post_id in rows]


async def remove_one_due(session: AsyncSession, post_id: int, open_bot: BotOpener, *, now: datetime) -> bool:
    """Remove one post whose time has come; True when it is gone from the channel."""
    post = await session.get(ChannelPost, int(post_id), populate_existing=True)
    if post is None or post.status not in IN_CHANNEL or post.delete_after is None or post.delete_after > now:
        return False
    channel = await session.scalar(
        select(ShopChannel).where(ShopChannel.id == post.channel_id, ShopChannel.shop_key == post.shop_key)
    )
    tenant = int(post.shop_key) or None
    async with open_bot(session, tenant) as bot:
        if channel is None or bot is None:
            await session.execute(
                update(ChannelPost).where(ChannelPost.id == int(post.id)).values(delete_after=None, error=ERROR_DELETE_REFUSED)
                .execution_options(synchronize_session=False)
            )
            await session.commit()
            return False
        return await _remove(session, bot, channel, post, due_by=now) is None


async def remove_due_posts(
    sessions: async_sessionmaker[AsyncSession], open_bot: BotOpener, *, now: datetime | None = None
) -> int:
    """Remove the posts whose removal time has come; how many are gone. One failure never stops the batch."""
    now = now or _now()
    async with sessions() as session:
        ids = await due_removal_ids(session, now=now)
    removed = 0
    for post_id in ids:
        try:
            async with sessions() as session:
                removed += int(await remove_one_due(session, post_id, open_bot, now=now))
        except Exception:
            logger.exception("timed removal of channel post %s failed", post_id)
    return removed
