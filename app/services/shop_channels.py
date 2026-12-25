"""Channels where a tenant's bot is an admin and may post with the tenant's buttons.

A tenant is the platform (``shop_key`` 0, the platform bot) or one shop (its own bot). A channel is recorded when
that bot is promoted in it. Telegram only lets a channel admin promote a bot, so the channel's consent comes with
the promotion; the tenant's consent is the promoter being its staff, otherwise the channel waits for staff to
approve it. Every read and write here is scoped by ``shop_key`` taken from the bot or the signed-in staff member,
never from a request field, and the bot's rights are read from Telegram again before they are relied on.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import Chat
from sqlalchemy import case, delete, literal, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ShopChannel
from app.services.message_buttons import shop_key
from app.services.numbers import to_fa_digits
from app.services.share_links import BUTTON_MODES, MODE_LINK, MODE_TAP

logger = logging.getLogger(__name__)

STATUS_PENDING = "pending"
STATUS_ACTIVE = "active"
STATUS_INACTIVE = "inactive"
STATUS_LABELS = {
    STATUS_PENDING: "در انتظار تأیید",
    STATUS_ACTIVE: "فعال",
    STATUS_INACTIVE: "ربات دسترسی ندارد",
}
CHANNEL_PERMISSION = "channel_posts"
CHANNELS_PER_TENANT = 20
TITLE_MAX = 128
USERNAME_MAX = 64
ADMIN_STATUSES = frozenset({"administrator", "creator"})
NOT_FOUND = "کانال پیدا نشد"
NOT_ACTIVE = "این کانال فعال نیست؛ اول دسترسی ربات را بررسی و کانال را تأیید کنید"
NO_POST_RIGHT = "ربات اجازهٔ ارسال پیام در این کانال را ندارد؛ در تنظیمات ادمین کانال «ارسال پیام» را روشن کنید"
NO_EDIT_RIGHT = "ربات اجازهٔ ویرایش پیام‌های این کانال را ندارد؛ در تنظیمات ادمین کانال «ویرایش پیام‌ها» را روشن کنید"
NOT_ADMIN = "ربات ادمین این کانال نیست؛ اول ربات را با دسترسی ارسال و ویرایش پیام ادمین کانال کنید"
PERSON_NOT_ADMIN = "شما ادمین این کانال نیستید"
TOO_MANY = f"حداکثر {to_fa_digits(CHANNELS_PER_TENANT)} کانال برای هر ربات"
MODE_LABELS = {MODE_LINK: "قابل فوروارد", MODE_TAP: "آمار دقیق لمس"}
MODE_HINTS = {
    MODE_LINK: "دکمه‌ها لینک ربات‌اند و با فوروارد پست هم می‌مانند؛ فقط کسانی شمرده می‌شوند که وارد ربات شوند.",
    MODE_TAP: "هر لمس دکمه شمرده می‌شود و بعد گفتگوی ربات باز می‌شود؛ با فوروارد پست، این دکمه‌ها نمی‌مانند.",
}
LINK_NOT_UNDERSTOOD = "لینک پست را نشناختم؛ پست را از کانال فوروارد کنید یا لینکی مثل https://t.me/name/123 بفرستید"
LINK_OTHER_CHANNEL = "این پست مال همین کانال نیست"
_POST_LINK_RE = re.compile(
    r"^(?:https?://)?(?:t\.me|telegram\.me)/(?:c/(?P<internal>\d{1,20})|(?P<username>[A-Za-z0-9_]{5,32}))"
    r"/(?P<message>\d{1,12})/?(?:[?#].*)?$"
)


@dataclass(frozen=True, slots=True)
class ChannelInfo:
    """A channel as Telegram names it."""

    chat_id: int
    title: str = ""
    username: str | None = None


@dataclass(frozen=True, slots=True)
class ChannelRights:
    """The bot's place in a channel as Telegram last reported it."""

    is_admin: bool = False
    can_post: bool = False
    can_edit: bool = False


NO_RIGHTS = ChannelRights()


def rights_from_member(member: object) -> ChannelRights:
    """Rights from a ``ChatMember`` of the bot; anything but an admin has none."""
    if getattr(member, "status", None) not in ADMIN_STATUSES:
        return NO_RIGHTS
    if getattr(member, "status", None) == "creator":
        return ChannelRights(True, True, True)
    return ChannelRights(
        True, bool(getattr(member, "can_post_messages", False)), bool(getattr(member, "can_edit_messages", False))
    )


def channel_info(chat: Chat) -> ChannelInfo:
    """The id, title and public username of a Telegram ``Chat``, cut to the column sizes."""
    username = str(chat.username or "").strip()[:USERNAME_MAX] or None
    return ChannelInfo(int(chat.id), str(chat.title or "")[:TITLE_MAX], username)


async def read_bot_rights(bot: Bot, chat_id: int) -> ChannelRights:
    """The bot's rights in ``chat_id`` from Telegram; a chat the bot cannot see gives none.

    A network failure is raised to the caller, which shows a safe message instead of guessing.
    """
    try:
        member = await bot.get_chat_member(int(chat_id), bot.id)
    except (TelegramBadRequest, TelegramForbiddenError):
        logger.info("bot %s cannot read its member row in chat %s", bot.id, chat_id, exc_info=True)
        return NO_RIGHTS
    return rights_from_member(member)


async def is_channel_admin(bot: Bot, chat_id: int, telegram_id: int) -> bool:
    """Whether the person is an admin of the channel, as Telegram says now."""
    try:
        member = await bot.get_chat_member(int(chat_id), int(telegram_id))
    except (TelegramBadRequest, TelegramForbiddenError):
        logger.info("member %s of chat %s not readable", telegram_id, chat_id, exc_info=True)
        return False
    return getattr(member, "status", None) in ADMIN_STATUSES


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def record_promotion(
    session: AsyncSession,
    *,
    shop_id: int | None,
    info: ChannelInfo,
    rights: ChannelRights,
    promoted_by: int | None,
    by_staff: bool,
) -> ShopChannel | None:
    """Record the bot's new rights in a channel; ``None`` when it is not an admin there (the row turns inactive).

    Promotion by the tenant's staff makes the channel active. A promotion by anyone else keeps an active channel
    active and leaves any other channel waiting for staff approval, so a stranger who adds the bot to their own
    channel never gets the tenant's buttons there without the tenant agreeing.
    """
    key = shop_key(shop_id)
    if not rights.is_admin:
        await mark_lost(session, shop_id=shop_id, chat_id=info.chat_id)
        return None
    if not by_staff and await _tenant_is_full(session, key, info.chat_id):
        logger.info("channel %s not recorded for tenant %s: limit reached", info.chat_id, key)
        return None
    status = case(
        (literal(bool(by_staff)), STATUS_ACTIVE),
        (ShopChannel.status == STATUS_ACTIVE, STATUS_ACTIVE),
        else_=STATUS_PENDING,
    )
    values = {
        "title": info.title, "username": info.username, "can_post": rights.can_post, "can_edit": rights.can_edit,
        "checked_at": _now(), "updated_at": _now(),
    }
    stmt = insert(ShopChannel).values(
        shop_key=key, chat_id=info.chat_id, added_by_telegram_id=promoted_by,
        status=STATUS_ACTIVE if by_staff else STATUS_PENDING, **values,
    )
    stmt = stmt.on_conflict_do_update(
        constraint="uq_shop_channels_shop_chat",
        set_={**values, "status": status, "added_by_telegram_id": promoted_by},
    ).returning(ShopChannel.id)
    channel_id = await session.scalar(stmt)
    await session.commit()
    return await session.get(ShopChannel, int(channel_id), populate_existing=True)


async def _tenant_is_full(session: AsyncSession, key: int, chat_id: int) -> bool:
    """The tenant already has its limit of channels and this chat is not one of them."""
    rows = list(await session.scalars(select(ShopChannel.chat_id).where(ShopChannel.shop_key == key).limit(CHANNELS_PER_TENANT + 1)))
    return len(rows) >= CHANNELS_PER_TENANT and int(chat_id) not in rows


async def mark_lost(session: AsyncSession, *, shop_id: int | None, chat_id: int) -> bool:
    """The bot is no longer an admin of the channel: stop using it until it is promoted again."""
    result = await session.execute(
        update(ShopChannel)
        .where(ShopChannel.shop_key == shop_key(shop_id), ShopChannel.chat_id == int(chat_id))
        .values(status=STATUS_INACTIVE, can_post=False, can_edit=False, checked_at=_now(), updated_at=_now())
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return bool(result.rowcount)


async def list_channels(session: AsyncSession, shop_id: int | None) -> list[ShopChannel]:
    """The tenant's channels, active first, then by title."""
    order = case((ShopChannel.status == STATUS_ACTIVE, 0), (ShopChannel.status == STATUS_PENDING, 1), else_=2)
    return list(
        await session.scalars(
            select(ShopChannel)
            .where(ShopChannel.shop_key == shop_key(shop_id))
            .order_by(order, ShopChannel.title, ShopChannel.id)
            .limit(CHANNELS_PER_TENANT)
        )
    )


async def get_channel(session: AsyncSession, shop_id: int | None, channel_id: int) -> ShopChannel | None:
    """One of the tenant's channels; another tenant's channel reads as missing."""
    return await session.scalar(
        select(ShopChannel).where(ShopChannel.id == int(channel_id), ShopChannel.shop_key == shop_key(shop_id))
    )


async def channel_for_chat(session: AsyncSession, shop_id: int | None, chat_id: int) -> ShopChannel | None:
    return await session.scalar(
        select(ShopChannel).where(ShopChannel.shop_key == shop_key(shop_id), ShopChannel.chat_id == int(chat_id))
    )


def require_right(channel: ShopChannel | None, *, post: bool = False, edit: bool = False) -> ShopChannel:
    """The channel when it is active and the bot had the right last time it was read; ``ValueError`` otherwise."""
    if channel is None:
        raise ValueError(NOT_FOUND)
    if channel.status != STATUS_ACTIVE:
        raise ValueError(NOT_ACTIVE)
    if post and not channel.can_post:
        raise ValueError(NO_POST_RIGHT)
    if edit and not channel.can_edit:
        raise ValueError(NO_EDIT_RIGHT)
    return channel


async def apply_rights(
    session: AsyncSession, channel: ShopChannel, rights: ChannelRights, *, approve: bool, info: ChannelInfo | None = None
) -> ShopChannel:
    """Save rights staff just had read from Telegram; ``approve`` makes a channel the bot administers active.

    Raises ``ValueError`` when the bot is not an admin any more (the channel is marked inactive first).
    """
    values: dict[str, object] = {
        "can_post": rights.can_post, "can_edit": rights.can_edit, "checked_at": _now(), "updated_at": _now(),
    }
    if info is not None:
        values.update(title=info.title or channel.title, username=info.username)
    if not rights.is_admin:
        values["status"] = STATUS_INACTIVE
    elif approve:
        values["status"] = STATUS_ACTIVE
    await session.execute(
        update(ShopChannel)
        .where(ShopChannel.id == int(channel.id), ShopChannel.shop_key == int(channel.shop_key))
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    await session.refresh(channel)
    if not rights.is_admin:
        raise ValueError(NOT_ADMIN)
    return channel


async def remove_channel(session: AsyncSession, shop_id: int | None, channel_id: int) -> int | None:
    """Forget one of the tenant's channels and its posts; the removed chat id, or ``None`` when it was not theirs."""
    chat_id = await session.scalar(
        delete(ShopChannel)
        .where(ShopChannel.id == int(channel_id), ShopChannel.shop_key == shop_key(shop_id))
        .returning(ShopChannel.chat_id)
    )
    await session.commit()
    return int(chat_id) if chat_id is not None else None


async def set_auto_buttons(
    session: AsyncSession, shop_id: int | None, channel_id: int, *, enabled: bool, buttons: str | None
) -> bool:
    """Turn the channel's automatic buttons on or off; ``buttons`` are rows already validated for this tenant."""
    if enabled and not buttons:
        raise ValueError("برای دکمهٔ خودکار دست‌کم یک دکمه انتخاب کنید")
    result = await session.execute(
        update(ShopChannel)
        .where(ShopChannel.id == int(channel_id), ShopChannel.shop_key == shop_key(shop_id))
        .values(auto_enabled=bool(enabled), auto_buttons=buttons, updated_at=_now())
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return bool(result.rowcount)


def channel_link(channel: ShopChannel) -> str | None:
    """The public ``t.me`` link of a channel with a username; private channels have none."""
    return f"https://t.me/{channel.username}" if channel.username else None


def post_link(channel: ShopChannel, message_id: int | None) -> str | None:
    """A link that opens one post: by username for a public channel, by internal id for a private one."""
    if not message_id:
        return None
    if channel.username:
        return f"https://t.me/{channel.username}/{int(message_id)}"
    internal = str(int(channel.chat_id)).removeprefix("-100")
    return f"https://t.me/c/{internal}/{int(message_id)}" if internal.isdigit() else None


@dataclass(frozen=True, slots=True)
class PostRef:
    """A post named by its link: a public channel's username or a private channel's internal id, and the message."""

    message_id: int
    username: str | None = None
    internal_id: int | None = None


def parse_post_link(raw: str | None) -> PostRef | None:
    """The post a ``t.me`` link names, or ``None`` for anything else."""
    match = _POST_LINK_RE.match(str(raw or "").strip())
    if match is None:
        return None
    message_id = int(match.group("message"))
    if message_id <= 0:
        return None
    internal = match.group("internal")
    return PostRef(message_id, match.group("username"), int(internal) if internal else None)


def link_matches(channel: ShopChannel, ref: PostRef) -> bool:
    """Whether the link points into ``channel`` (by username, or by the private channel id)."""
    if ref.username is not None:
        return bool(channel.username) and channel.username.lower() == ref.username.lower()
    return ref.internal_id is not None and str(int(channel.chat_id)) == f"-100{ref.internal_id}"


def message_id_in_channel(channel: ShopChannel, link: str) -> int:
    """The message id of a post link of this channel; ``ValueError`` with a safe reason otherwise."""
    ref = parse_post_link(link)
    if ref is None:
        raise ValueError(LINK_NOT_UNDERSTOOD)
    if not link_matches(channel, ref):
        raise ValueError(LINK_OTHER_CHANNEL)
    return ref.message_id


BUTTONS_CAPTION_MAX = 64
_CAPTION_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


def clean_buttons_caption(raw: object) -> str:
    """The text of a forwarded post's buttons message as plain text; ``ValueError`` when empty or too long."""
    text = _CAPTION_CONTROL_RE.sub("", str(raw or "")).strip()
    if not text:
        raise ValueError("متن پیام دکمه‌ها را بنویسید")
    if len(text) > BUTTONS_CAPTION_MAX:
        raise ValueError(f"متن پیام دکمه‌ها حداکثر {to_fa_digits(BUTTONS_CAPTION_MAX)} نویسه است")
    return text


async def set_buttons_caption(session: AsyncSession, shop_id: int | None, channel_id: int, caption: str | None) -> bool:
    """Save the text of the message that carries a forwarded post's buttons; ``None`` goes back to the default."""
    value = clean_buttons_caption(caption) if caption is not None else None
    result = await session.execute(
        update(ShopChannel)
        .where(ShopChannel.id == int(channel_id), ShopChannel.shop_key == shop_key(shop_id))
        .values(buttons_caption=value, updated_at=_now())
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return bool(result.rowcount)


async def set_button_mode(session: AsyncSession, shop_id: int | None, channel_id: int, mode: str) -> bool:
    """How the channel's buttons work from now on: «link» (survive a forward) or «tap» (every tap counted).

    Posts already in the channel keep their buttons until their buttons are saved again.
    """
    if mode not in BUTTON_MODES:
        raise ValueError("حالت دکمه نامعتبر است")
    result = await session.execute(
        update(ShopChannel)
        .where(ShopChannel.id == int(channel_id), ShopChannel.shop_key == shop_key(shop_id))
        .values(button_mode=mode, updated_at=_now())
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return bool(result.rowcount)
