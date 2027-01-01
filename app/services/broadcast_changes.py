"""Take a sent group message back, or edit it, in the chats it reached.

The send worker keeps the message id of every delivery (``broadcast_messages``) for as long as Telegram lets a bot
delete a message. A change is one row of ``broadcast_changes`` with its own cursor and lease; the same worker tick
goes through the chats in throttled steps. Both operations can be repeated safely: a message that is already gone,
or already reads like this, counts as done. So a worker that died, or a chat Telegram did not answer for, needs no
review state; that chat keeps its row and the sender can start the change again.

A message that is still going out must be stopped first, so the change never races the sender.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramRetryAfter
from aiogram.types import InlineKeyboardMarkup
from sqlalchemy import ColumnElement, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BroadcastChange, BroadcastLog, BroadcastMessage
from app.services.broadcast import shop_scope_filter
from app.services.broadcast_media import text_limit
from app.services.broadcast_queue import (
    ACTIVE_STATUSES,
    BATCH_SIZE,
    LEASE_MINUTES,
    SEND_DELAY_SECONDS,
    TELEGRAM_TEXT_MAX,
    broadcast_keyboard,
    clean_platform_text,
)
from app.services.broadcast_test_send import tenant_bot
from app.services.message_buttons import shop_may_link
from app.services.personal_texts import personal_bodies
from app.services.shop_broadcast import clean_shop_broadcast_text

logger = logging.getLogger("pgclock.broadcast")

# Telegram lets a bot delete its message only this long after sending it.
CHANGE_WINDOW = timedelta(hours=48)
KIND_DELETE, KIND_EDIT = "delete", "edit"
STATE_OPEN, STATE_DONE, STATE_FAILED = "open", "done", "failed"
CHANGE_LABELS = {KIND_DELETE: "پاک کردن از چت‌ها", KIND_EDIT: "ویرایش در چت‌ها"}
CHANGE_BUDGET_SECONDS = 20
PRUNE_BATCH = 5000

NOT_FOUND = "این پیام پیدا نشد"
STILL_SENDING = "ارسال این پیام هنوز تمام نشده است؛ اول آن را متوقف کنید"
NOTHING_LEFT = "پیامی برای تغییر نمانده؛ تلگرام فقط تا ۴۸ ساعت بعد از ارسال اجازه می‌دهد"
EDIT_RUNNING = "ویرایش قبلی هنوز تمام نشده است؛ چند دقیقه بعد دوباره امتحان کنید"
DELETE_RUNNING = "این پیام در حال پاک شدن از چت‌هاست"
SAME_TEXT = "متن تغییری نکرده است"

_ALREADY_DONE = {
    KIND_DELETE: ("message to delete not found",),
    KIND_EDIT: ("message is not modified",),
}


@dataclass(frozen=True, slots=True)
class ChangeView:
    """What the history page shows: how many chats can still be changed, and the last change."""

    reachable: int
    last: BroadcastChange | None

    @property
    def is_running(self) -> bool:
        return self.last is not None and self.last.status == STATE_OPEN


@dataclass(frozen=True, slots=True)
class _Work:
    """What one batch of a leased change needs."""

    broadcast_id: int
    shop_id: int | None
    kind: str
    body: str
    with_media: bool
    buttons: str | None
    share: bool
    cursor: int


@dataclass(frozen=True, slots=True)
class _Chat:
    user_id: int
    chat_id: int
    message_id: int


def _in_window() -> ColumnElement[bool]:
    return BroadcastMessage.sent_at > datetime.now(timezone.utc) - CHANGE_WINDOW


async def _count_reachable(session: AsyncSession, broadcast_id: int) -> int:
    query = select(func.count()).select_from(BroadcastMessage)
    return int(await session.scalar(query.where(BroadcastMessage.broadcast_id == broadcast_id, _in_window())) or 0)


async def reachable_counts(session: AsyncSession, logs: list[BroadcastLog]) -> dict[int, int]:
    """For a list of the caller's own messages: in how many chats each can still be taken back (absent when none).

    A message that is still going out, or already being changed, is left out.
    """
    ids = [int(log.id) for log in logs if log.status not in ACTIVE_STATUSES]
    if not ids:
        return {}
    changing = select(BroadcastChange.id).where(
        BroadcastChange.broadcast_id == BroadcastMessage.broadcast_id, BroadcastChange.status == STATE_OPEN
    )
    rows = await session.execute(
        select(BroadcastMessage.broadcast_id, func.count())
        .where(BroadcastMessage.broadcast_id.in_(ids), _in_window(), ~changing.exists())
        .group_by(BroadcastMessage.broadcast_id)
    )
    return {int(log_id): int(count) for log_id, count in rows}


async def change_view(session: AsyncSession, log: BroadcastLog) -> ChangeView:
    """What can still be done to ``log``, which the caller loaded in its own tenant."""
    last = await session.scalar(
        select(BroadcastChange).where(BroadcastChange.broadcast_id == log.id).order_by(BroadcastChange.id.desc()).limit(1)
    )
    reachable = 0 if log.status in ACTIVE_STATUSES else await _count_reachable(session, int(log.id))
    return ChangeView(reachable=reachable, last=last)


async def _finished_broadcast(session: AsyncSession, log_id: int, shop_id: int | None) -> BroadcastLog:
    log = await session.scalar(
        select(BroadcastLog)
        .where(BroadcastLog.id == int(log_id), shop_scope_filter(shop_id=shop_id))
        # The worker changes the status in its own session; read the current row, not a cached one.
        .execution_options(populate_existing=True)
    )
    if log is None:
        raise ValueError(NOT_FOUND)
    if log.status in ACTIVE_STATUSES:
        raise ValueError(STILL_SENDING)
    return log


async def _open_change(session: AsyncSession, broadcast_id: int) -> BroadcastChange | None:
    return await session.scalar(
        select(BroadcastChange).where(BroadcastChange.broadcast_id == broadcast_id, BroadcastChange.status == STATE_OPEN)
    )


async def _add_change(
    session: AsyncSession, log: BroadcastLog, kind: str, *, text: str | None, created_by: str | None
) -> BroadcastChange:
    """Insert the change; when another request opened the same kind first, that one is returned."""
    total = await _count_reachable(session, int(log.id))
    if not total:
        raise ValueError(NOTHING_LEFT)
    broadcast_id = int(log.id)
    change = BroadcastChange(
        broadcast_id=broadcast_id, kind=kind, text=text, total=total, status=STATE_OPEN,
        created_by=(created_by or "")[:128] or None,
    )
    session.add(change)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        running = await _open_change(session, broadcast_id)
        if running is None or running.kind != kind or running.text != text:
            raise ValueError(EDIT_RUNNING) from None
        return running
    return change


async def queue_delete(session: AsyncSession, log_id: int, *, shop_id: int | None, created_by: str | None) -> BroadcastChange:
    """Remove the tenant's finished message from every chat still in the window; a repeat returns the running one."""
    log = await _finished_broadcast(session, log_id, shop_id)
    running = await _open_change(session, int(log.id))
    if running is not None and running.kind == KIND_DELETE:
        return running
    # A message that is going away needs no edit any more.
    await session.execute(
        update(BroadcastChange)
        .where(BroadcastChange.broadcast_id == log.id, BroadcastChange.status == STATE_OPEN, BroadcastChange.kind == KIND_EDIT)
        .values(status=STATE_FAILED, completed_at=datetime.now(timezone.utc))
        .execution_options(synchronize_session=False)
    )
    return await _add_change(session, log, KIND_DELETE, text=None, created_by=created_by)


async def queue_edit(
    session: AsyncSession, log_id: int, *, shop_id: int | None, text: str, created_by: str | None
) -> BroadcastChange:
    """Replace the text of the tenant's finished message in the chats; its photo and buttons stay."""
    log = await _finished_broadcast(session, log_id, shop_id)
    with_media = bool(log.media_kind)
    if shop_id is None:
        body = clean_platform_text(text, with_media=with_media)
    else:
        allow_links = await shop_may_link(session, shop_id)
        body = clean_shop_broadcast_text(text, with_media=with_media, allow_links=allow_links)
    running = await _open_change(session, int(log.id))
    if running is not None:
        if running.kind == KIND_EDIT and running.text == body:
            return running
        raise ValueError(DELETE_RUNNING if running.kind == KIND_DELETE else EDIT_RUNNING)
    if body == log.text and not await _has_failed_edit(session, log):
        raise ValueError(SAME_TEXT)
    # The history, a resend and the next edit all show the message as it reads from now on.
    log.text, log.is_html = body, True
    return await _add_change(session, log, KIND_EDIT, text=body, created_by=created_by)


async def _has_failed_edit(session: AsyncSession, log: BroadcastLog) -> bool:
    """The last edit did not reach every chat, so sending the same text again is not pointless."""
    last = (await change_view(session, log)).last
    return last is not None and last.kind == KIND_EDIT and (last.status == STATE_FAILED or last.fail_count > 0)


async def _take_lease(session: AsyncSession, change_id: int) -> str | None:
    """Lease the change; not while the send worker still holds the message's own lease."""
    now = datetime.now(timezone.utc)
    token = secrets.token_hex(16)
    still_sending = select(BroadcastLog.id).where(
        BroadcastLog.id == BroadcastChange.broadcast_id, BroadcastLog.locked_until >= now
    )
    claim = await session.execute(
        update(BroadcastChange)
        .where(
            BroadcastChange.id == change_id,
            BroadcastChange.status == STATE_OPEN,
            or_(BroadcastChange.locked_until.is_(None), BroadcastChange.locked_until < now),
            ~still_sending.exists(),
        )
        .values(lock_token=token, locked_until=now + timedelta(minutes=LEASE_MINUTES))
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return token if claim.rowcount == 1 else None


def _owned(change_id: int, token: str) -> tuple[ColumnElement[bool], ...]:
    return (
        BroadcastChange.id == change_id,
        BroadcastChange.lock_token == token,
        BroadcastChange.status == STATE_OPEN,
        BroadcastChange.locked_until >= datetime.now(timezone.utc),
    )


async def _set(session: AsyncSession, change_id: int, token: str, **values: object) -> bool:
    """Write to the change while it is still leased by this worker; False when the lease is gone."""
    changed = await session.execute(
        update(BroadcastChange).where(*_owned(change_id, token)).values(**values).execution_options(synchronize_session=False)
    )
    return changed.rowcount == 1


async def _load_work(session: AsyncSession, change_id: int) -> _Work:
    row = (
        await session.execute(
            select(
                BroadcastChange.kind, BroadcastChange.text, BroadcastChange.cursor_id, BroadcastLog.id, BroadcastLog.shop_id,
                BroadcastLog.media_kind, BroadcastLog.buttons, BroadcastLog.share_buttons,
            )
            .join(BroadcastLog, BroadcastLog.id == BroadcastChange.broadcast_id)
            .where(BroadcastChange.id == change_id)
        )
    ).one()
    return _Work(
        broadcast_id=int(row.id), shop_id=row.shop_id, kind=row.kind, body=row.text or "", with_media=bool(row.media_kind),
        buttons=row.buttons, share=bool(row.share_buttons), cursor=int(row.cursor_id),
    )


async def _next_chats(session: AsyncSession, work: _Work, limit: int) -> list[_Chat]:
    rows = await session.execute(
        select(BroadcastMessage.user_id, BroadcastMessage.chat_id, BroadcastMessage.message_id)
        .where(BroadcastMessage.broadcast_id == work.broadcast_id, BroadcastMessage.user_id > work.cursor, _in_window())
        .order_by(BroadcastMessage.user_id)
        .limit(limit)
    )
    return [_Chat(*(int(value) for value in row)) for row in rows]


async def _edit_parts(
    session: AsyncSession, bot: Bot, work: _Work, chats: list[_Chat]
) -> tuple[dict[int, str], InlineKeyboardMarkup | None]:
    """Each reader's new text and the message's own buttons, which an edit without them would remove."""
    if work.kind != KIND_EDIT:
        return {}, None
    limit = text_limit(with_media=work.with_media, default=TELEGRAM_TEXT_MAX)
    bodies = await personal_bodies(session, work.body, [chat.user_id for chat in chats], shop_id=work.shop_id, limit=limit)
    keyboard = await broadcast_keyboard(session, bot, work.buttons, shop_id=work.shop_id, share=work.share)
    return bodies, InlineKeyboardMarkup(inline_keyboard=keyboard) if keyboard else None


async def _apply(bot: Bot, work: _Work, chat: _Chat, body: str, markup: InlineKeyboardMarkup | None) -> bool:
    """Change one chat; True when the message is now as asked. A flood wait is the caller's."""
    place = {"chat_id": chat.chat_id, "message_id": chat.message_id}
    try:
        if work.kind == KIND_DELETE:
            await bot.delete_message(**place)
        elif work.with_media:
            await bot.edit_message_caption(**place, caption=body, parse_mode="HTML", reply_markup=markup)
        else:
            await bot.edit_message_text(**place, text=body, parse_mode="HTML", reply_markup=markup)
    except TelegramRetryAfter:
        raise
    except TelegramBadRequest as exc:
        return any(words in str(exc.message).lower() for words in _ALREADY_DONE[work.kind])
    except TelegramAPIError:
        # Blocked bot, lost answer: the chat keeps its row, and repeating the change is harmless.
        logger.debug("broadcast %s: %s not applied for user %s", work.broadcast_id, work.kind, chat.user_id, exc_info=True)
        return False
    return True


async def _record(session: AsyncSession, change_id: int, token: str, work: _Work, chat: _Chat, *, applied: bool) -> bool:
    """Count one chat and, once its message is gone, forget its id; False when the lease is gone."""
    if applied and work.kind == KIND_DELETE:
        await session.execute(
            delete(BroadcastMessage).where(
                BroadcastMessage.broadcast_id == work.broadcast_id, BroadcastMessage.user_id == chat.user_id
            )
        )
    count = {"ok_count": BroadcastChange.ok_count + 1} if applied else {"fail_count": BroadcastChange.fail_count + 1}
    owned = await _set(session, change_id, token, cursor_id=chat.user_id, **count)
    await session.commit()
    return owned


async def process_change_batch(
    session: AsyncSession, change_id: int, bot: Bot, *, batch_size: int = BATCH_SIZE, delay: float = SEND_DELAY_SECONDS
) -> bool:
    """Change the next chats. Returns True while there may be more to do."""
    token = await _take_lease(session, int(change_id))
    if token is None:
        return False
    hold = None
    try:
        work = await _load_work(session, change_id)
        chats = await _next_chats(session, work, batch_size)
        bodies, markup = await _edit_parts(session, bot, work, chats)
        # Only reads happened; end the transaction so nothing waits on Telegram inside one.
        await session.commit()
        for chat in chats:
            try:
                applied = await _apply(bot, work, chat, bodies.get(chat.user_id, work.body), markup)
            except TelegramRetryAfter as exc:
                hold = datetime.now(timezone.utc) + timedelta(seconds=max(1, exc.retry_after))
                return False
            if not await _record(session, change_id, token, work, chat, applied=applied):
                return False
            if delay:
                await asyncio.sleep(delay)
        if len(chats) < batch_size:
            await _set(session, change_id, token, status=STATE_DONE, completed_at=datetime.now(timezone.utc))
            await session.commit()
            return False
        return True
    finally:
        await _release(session, change_id, token, hold)


async def _release(session: AsyncSession, change_id: int, token: str, until: datetime | None) -> None:
    await session.execute(
        update(BroadcastChange)
        .where(BroadcastChange.id == change_id, BroadcastChange.lock_token == token)
        .values(lock_token=None, locked_until=until)
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def _prune(session: AsyncSession) -> None:
    """Forget the ids of messages Telegram no longer lets the bot delete."""
    old = (
        select(BroadcastMessage.broadcast_id, BroadcastMessage.user_id)
        .where(BroadcastMessage.sent_at <= datetime.now(timezone.utc) - CHANGE_WINDOW)
        .limit(PRUNE_BATCH)
        .subquery()
    )
    await session.execute(
        delete(BroadcastMessage)
        .where(BroadcastMessage.broadcast_id == old.c.broadcast_id, BroadcastMessage.user_id == old.c.user_id)
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def _open_changes(session: AsyncSession) -> list[tuple[int, int | None]]:
    now = datetime.now(timezone.utc)
    rows = await session.execute(
        select(BroadcastChange.id, BroadcastLog.shop_id)
        .join(BroadcastLog, BroadcastLog.id == BroadcastChange.broadcast_id)
        .where(
            BroadcastChange.status == STATE_OPEN,
            or_(BroadcastChange.locked_until.is_(None), BroadcastChange.locked_until < now),
        )
        .order_by(BroadcastChange.id)
        .limit(5)
    )
    return [(int(change_id), shop_id) for change_id, shop_id in rows]


async def _fail(session: AsyncSession, change_id: int) -> None:
    """End a change whose shop has no bot any more."""
    await session.execute(
        update(BroadcastChange)
        .where(BroadcastChange.id == change_id, BroadcastChange.status == STATE_OPEN)
        .values(status=STATE_FAILED, completed_at=datetime.now(timezone.utc))
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def _advance(session: AsyncSession, change_id: int, bot: Bot, deadline: float) -> None:
    while time.monotonic() < deadline and await process_change_batch(session, change_id, bot):
        pass


async def _run_change(session: AsyncSession, change_id: int, shop_id: int | None, *, bot: Bot, deadline: float) -> None:
    if shop_id is None:
        await _advance(session, change_id, bot, deadline)
        return
    async with tenant_bot(session, shop_id) as shop_bot:
        if shop_bot is None:
            logger.warning("broadcast change %s: shop %s has no usable bot", change_id, shop_id)
            await _fail(session, change_id)
            return
        await _advance(session, change_id, shop_bot, deadline)


async def run_change_worker(
    session_factory: Callable[[], AsyncSession], bot: Bot, *, budget_seconds: float = CHANGE_BUDGET_SECONDS
) -> None:
    """One scheduler tick: advance each open change until the time budget is used. ``bot`` is the platform's."""
    async with session_factory() as session:
        await _prune(session)
        changes = await _open_changes(session)
    deadline = time.monotonic() + budget_seconds
    for change_id, shop_id in changes:
        try:
            async with session_factory() as session:
                await _run_change(session, change_id, shop_id, bot=bot, deadline=deadline)
        except Exception:
            logger.exception("broadcast change failed id=%s", change_id)
