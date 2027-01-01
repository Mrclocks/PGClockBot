"""Durable broadcasts: queued once, sent in small throttled steps by a background worker.

A broadcast row keeps its progress (a keyset cursor and counts), a lease and the user a message is
being sent to. A worker that dies mid-send leaves that user marked in flight; the next worker counts
the outcome as unknown and moves past the user, so nobody is messaged twice. Platform rows
(``shop_id IS NULL``) use the platform bot; shop rows use that shop's bot and that shop's customers.
"""
from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import ColumnElement, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, BroadcastLog, BroadcastMessage, ChannelPost
from app.services.broadcast import shop_scope_filter
from app.services.broadcast_audience import (
    AudienceSpec,
    StoredAudienceError,
    audience_clause,
    checked_spec,
    count_audience,
    load_spec,
    make_spec,
)
from app.services.broadcast_failures import (
    KIND_UNKNOWN,
    failure_kind,
    mark_unreachable,
    record_failure,
    retry_clause,
)
from app.services.broadcast_media import (
    CAPTION_TOO_LONG,
    KIND_PHOTO,
    BroadcastMedia,
    media_from_row,
    prune_uploads,
    stored_path,
    text_limit,
)
from app.services.broadcast_schedule import checked_send_after
from app.services.campaigns import RECIPIENT_LIMIT
from app.services.group_message_text import outgoing_html
from app.services.main_menu_button import suppress_main_menu
from app.services.message_buttons import stored_keyboard
from app.services.numbers import to_fa_digits
from app.services.personal_texts import personal_bodies
from app.services.share_links import stored_share_keyboard
from app.services.telegram_html import normalize_telegram_html

logger = logging.getLogger("pgclock.broadcast")

MAX_TEXT_LENGTH = 4000
# Telegram's own limit, for a text that grew when its variables were filled.
TELEGRAM_TEXT_MAX = 4096
BATCH_SIZE = 100
SEND_DELAY_SECONDS = 0.05
LEASE_MINUTES = 5
TICK_BUDGET_SECONDS = 45
STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_CANCELLED = "cancelled"
STATUS_FAILED = "failed"
ACTIVE_STATUSES = (STATUS_QUEUED, STATUS_RUNNING)
STATUS_LABELS = {
    STATUS_QUEUED: "در صف ارسال",
    STATUS_RUNNING: "در حال ارسال",
    STATUS_DONE: "ارسال شد",
    STATUS_CANCELLED: "لغو شد",
    STATUS_FAILED: "ناموفق",
}
OUTCOME_OK, OUTCOME_FAILED, OUTCOME_UNKNOWN = "ok", "failed", "unknown"
PLATFORM_REQUEST_KEY_PREFIX = "platform-"
REQUEST_TOKEN_BYTES = 16
_REQUEST_TOKEN_RE = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True, slots=True)
class BroadcastRequest:
    """What a submit adds to a broadcast: its request token (repeat-safe), validated button rows, send time and media."""

    token: object = None
    buttons: str | None = None
    send_after: datetime | None = None
    media: BroadcastMedia | None = None
    # Screen and plan buttons go out as links that open the bot, so they survive a forward (share_links).
    share_buttons: bool = False


@dataclass(frozen=True, slots=True)
class OutgoingMessage:
    """What the worker sends each recipient of one broadcast."""

    body: str
    markup: InlineKeyboardMarkup | None = None
    media: BroadcastMedia | None = None
    upload: Path | None = None  # the stored web upload, while the bot has no file id for it


def media_columns(media: BroadcastMedia | None) -> dict[str, str | None]:
    """The broadcast row values that store ``media``."""
    if media is None:
        return {"media_kind": None, "media_file_id": None, "media_file": None}
    return {"media_kind": media.kind, "media_file_id": media.file_id, "media_file": media.file_name}


@dataclass(frozen=True, slots=True)
class SendResult:
    """How one recipient's send ended, and the failure reason kind when it was not delivered.

    ``message_id`` is the delivered message in the recipient's chat, kept so it can be taken back or edited.
    """

    outcome: str
    kind: str | None = None
    message_id: int | None = None


@dataclass(frozen=True, slots=True)
class RetrySource:
    """The broadcast a resend belongs to (None for an ordinary broadcast) and whether unknown outcomes are resent."""

    broadcast_id: int | None = None
    include_unknown: bool = False


def recipient_clauses(spec: AudienceSpec, *, shop_id: int | None, retry: RetrySource) -> list[ColumnElement[bool]]:
    """Who a broadcast sends to: its audience now, narrowed for a resend to the people the original did not reach."""
    clauses = list(audience_clause(spec, shop_id=shop_id))
    if retry.broadcast_id is not None:
        clauses.append(retry_clause(retry.broadcast_id, include_unknown=bool(retry.include_unknown)))
    return clauses


def new_request_token() -> str:
    """A token a confirm screen or form carries, so a repeated submit queues one broadcast."""
    return secrets.token_hex(REQUEST_TOKEN_BYTES)


def platform_request_key(token: object) -> str | None:
    """The stored key for a platform broadcast token; None for a missing or malformed one."""
    raw = str(token or "").strip().lower()
    return f"{PLATFORM_REQUEST_KEY_PREFIX}{raw}" if _REQUEST_TOKEN_RE.fullmatch(raw) else None


def _spec(audience: AudienceSpec | str) -> AudienceSpec:
    """A platform audience; a bare key (the bot's audience buttons) is that segment with its defaults."""
    return audience if isinstance(audience, AudienceSpec) else make_spec(str(audience or ""), shop_id=None)


def clean_platform_text(text: str | None, *, with_media: bool = False) -> str:
    """A platform message body as Telegram HTML it accepts; ``ValueError`` when empty or too long.

    With media the body is the caption: it may be empty and is limited to Telegram's caption length.
    """
    body = normalize_telegram_html((text or "").strip())
    if not body and not with_media:
        raise ValueError("متن پیام خالی است")
    if len(body) > text_limit(with_media=with_media, default=MAX_TEXT_LENGTH):
        raise ValueError(CAPTION_TOO_LONG if with_media else f"متن پیام خیلی طولانی است (حداکثر {to_fa_digits(MAX_TEXT_LENGTH)})")
    return body


def scheduled_spec(spec: AudienceSpec, send_after: datetime | None) -> AudienceSpec:
    """A scheduled message's time windows («expires within 3 days») count from its send time, not from now."""
    return replace(spec, as_of=send_after) if send_after is not None else spec


async def count_platform_targets(session: AsyncSession, audience: AudienceSpec | str) -> int:
    """How many people a platform broadcast to ``audience`` reaches now."""
    return await count_audience(session, _spec(audience), shop_id=None)


async def queue_broadcast(
    session: AsyncSession,
    *,
    text: str,
    audience: AudienceSpec | str,
    created_by: str | None,
    request: BroadcastRequest | None = None,
) -> BroadcastLog:
    """Record a platform broadcast and its audience size; the worker sends it.

    The text is normalized to HTML Telegram accepts, so one stray ``<`` cannot fail the broadcast
    for every recipient. A repeated request token returns the broadcast it already queued; the
    request's buttons are rows already validated by ``message_buttons`` (``dump_buttons``).
    """
    request = request or BroadcastRequest()
    body = clean_platform_text(text, with_media=request.media is not None)
    spec = _spec(audience)
    key = platform_request_key(request.token)
    if key is not None:
        existing = await session.scalar(select(BroadcastLog).where(BroadcastLog.request_key == key))
        if existing is not None:
            return existing
    send_after = checked_send_after(request.send_after)
    spec = await checked_spec(session, scheduled_spec(spec, send_after), shop_id=None)
    total = await count_audience(session, spec, shop_id=None)
    if not total:
        raise ValueError("مخاطبی برای این گروه وجود ندارد")
    log = BroadcastLog(
        audience=spec.segment,
        audience_spec=spec.to_json(),
        text=body,
        is_html=True,
        total=total,
        created_by=(created_by or "")[:128] or None,
        status=STATUS_QUEUED,
        shop_id=None,
        request_key=key,
        buttons=request.buttons,
        send_after=send_after,
        share_buttons=bool(request.share_buttons),
        **media_columns(request.media),
    )
    session.add(log)
    try:
        await session.commit()
    except IntegrityError:
        # A concurrent submit with the same token won the insert; return its broadcast.
        await session.rollback()
        again = await session.scalar(select(BroadcastLog).where(BroadcastLog.request_key == key)) if key else None
        if again is None:
            raise
        return again
    return log


async def cancel_broadcast(
    session: AsyncSession,
    log_id: int,
    *,
    shop_id: int | None = None,
) -> bool:
    """Stop a queued or running broadcast in one tenant; messages already sent stay sent."""
    changed = await session.execute(
        update(BroadcastLog)
        .where(
            BroadcastLog.id == int(log_id),
            shop_scope_filter(shop_id=shop_id),
            BroadcastLog.status.in_(ACTIVE_STATUSES),
        )
        .values(status=STATUS_CANCELLED, completed_at=datetime.now(timezone.utc))
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return changed.rowcount == 1


async def mark_broadcast_failed(
    session: AsyncSession,
    log_id: int,
    *,
    shop_id: int | None = None,
) -> bool:
    """End an active broadcast that cannot run (for example a shop with no bot)."""
    changed = await session.execute(
        update(BroadcastLog)
        .where(
            BroadcastLog.id == int(log_id),
            shop_scope_filter(shop_id=shop_id),
            BroadcastLog.status.in_(ACTIVE_STATUSES),
        )
        .values(
            status=STATUS_FAILED,
            completed_at=datetime.now(timezone.utc),
            lock_token=None,
            locked_until=None,
            inflight_id=None,
        )
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return changed.rowcount == 1


def _is_due(now: datetime) -> ColumnElement[bool]:
    """Not scheduled, or its send time has come."""
    return or_(BroadcastLog.send_after.is_(None), BroadcastLog.send_after <= now)


async def active_broadcast_jobs(
    session: AsyncSession, *, limit: int = 5
) -> list[tuple[int, int | None]]:
    now = datetime.now(timezone.utc)
    rows = (
        await session.execute(
            select(BroadcastLog.id, BroadcastLog.shop_id)
            .where(
                BroadcastLog.status.in_(ACTIVE_STATUSES),
                or_(BroadcastLog.locked_until.is_(None), BroadcastLog.locked_until < now),
                _is_due(now),
            )
            .order_by(BroadcastLog.id)
            .limit(max(1, min(int(limit), 20)))
        )
    ).all()
    return [(int(log_id), int(shop_id) if shop_id is not None else None) for log_id, shop_id in rows]


async def _take_lease(session: AsyncSession, log_id: int) -> str | None:
    now = datetime.now(timezone.utc)
    token = secrets.token_hex(16)
    claim = await session.execute(
        update(BroadcastLog)
        .where(
            BroadcastLog.id == log_id,
            BroadcastLog.status.in_(ACTIVE_STATUSES),
            or_(BroadcastLog.locked_until.is_(None), BroadcastLog.locked_until < now),
            _is_due(now),
        )
        .values(status=STATUS_RUNNING, lock_token=token, locked_until=now + timedelta(minutes=LEASE_MINUTES))
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return token if claim.rowcount == 1 else None


def _owned(log_id: int, token: str):
    now = datetime.now(timezone.utc)
    return (
        BroadcastLog.id == log_id,
        BroadcastLog.lock_token == token,
        BroadcastLog.status == STATUS_RUNNING,
        BroadcastLog.locked_until >= now,
    )


async def _settle_crashed_send(session: AsyncSession, log_id: int, token: str) -> None:
    """A user left in flight by a dead worker has an unknown outcome: count it and move past it."""
    settled = await session.execute(
        update(BroadcastLog)
        .where(*_owned(log_id, token), BroadcastLog.inflight_id.is_not(None))
        .values(cursor_id=BroadcastLog.inflight_id, inflight_id=None, review_count=BroadcastLog.review_count + 1)
        .returning(BroadcastLog.cursor_id)
        .execution_options(synchronize_session=False)
    )
    user_id = settled.scalar_one_or_none()
    if user_id is not None:
        await record_failure(session, broadcast_id=log_id, user_id=int(user_id), kind=KIND_UNKNOWN)
    await session.commit()


async def _mark_inflight(session: AsyncSession, log_id: int, token: str, user_id: int) -> bool:
    """Persist the target before the network call; False when the lease was lost or cancelled."""
    marked = await session.execute(
        update(BroadcastLog).where(*_owned(log_id, token)).values(inflight_id=user_id).execution_options(synchronize_session=False)
    )
    await session.commit()
    return marked.rowcount == 1


async def _record(
    session: AsyncSession, log_id: int, token: str, user_id: int, result: SendResult, *, shop_id: int | None
) -> None:
    """Count the outcome and, for a recipient not reached, its reason, in one transaction under the lease.

    The id of a delivered message is kept even when the broadcast was stopped meanwhile: the message is in the chat.
    """
    counts = {
        OUTCOME_OK: {"ok_count": BroadcastLog.ok_count + 1},
        OUTCOME_FAILED: {"fail_count": BroadcastLog.fail_count + 1},
        OUTCOME_UNKNOWN: {"review_count": BroadcastLog.review_count + 1},
    }[result.outcome]
    counted = await session.execute(
        update(BroadcastLog).where(*_owned(log_id, token)).values(cursor_id=user_id, inflight_id=None, **counts)
        .execution_options(synchronize_session=False)
    )
    if counted.rowcount == 1 and result.kind is not None:
        await record_failure(session, broadcast_id=log_id, user_id=user_id, kind=result.kind)
        await mark_unreachable(session, user_id=user_id, shop_id=shop_id, kind=result.kind)
    if result.message_id is not None:
        await _remember_message(session, log_id, user_id, result.message_id)
    await session.commit()


async def _remember_message(session: AsyncSession, log_id: int, user_id: int, message_id: int) -> None:
    """Keep the delivered message in the caller's transaction; nothing when its history row or person is gone."""
    delivered = (
        select(BroadcastLog.id, BotUser.id, BotUser.telegram_id, literal(message_id))
        .where(BroadcastLog.id == log_id, BotUser.id == user_id)
    )
    await session.execute(
        insert(BroadcastMessage)
        .from_select(["broadcast_id", "user_id", "chat_id", "message_id"], delivered)
        .on_conflict_do_nothing()
    )


async def _send(bot: Bot, telegram_id: int, message: OutgoingMessage) -> tuple[SendResult, str | None]:
    """How the send ended and, after the first upload of a stored file, the file id Telegram gave it."""
    extra = {"reply_markup": message.markup} if message.markup is not None else {}
    try:
        with suppress_main_menu():
            if message.media is None:
                sent = await bot.send_message(telegram_id, message.body, parse_mode="HTML", **extra)
                return _delivered(sent), None
            sent = await _send_media(bot, telegram_id, message, extra)
    except (TelegramForbiddenError, TelegramBadRequest) as exc:
        return SendResult(OUTCOME_FAILED, failure_kind(exc)), None
    return _delivered(sent), (None if message.media.file_id else learned_file_id(sent))


def _delivered(sent: Message | None) -> SendResult:
    return SendResult(OUTCOME_OK, message_id=getattr(sent, "message_id", None))


async def _send_media(bot: Bot, telegram_id: int, message: OutgoingMessage, extra: dict) -> Message:
    media = message.media
    source = media.file_id or FSInputFile(message.upload)
    caption = {"caption": message.body, "parse_mode": "HTML"} if message.body else {}
    if media.kind == KIND_PHOTO:
        return await bot.send_photo(telegram_id, source, **caption, **extra)
    return await bot.send_video(telegram_id, source, supports_streaming=True, **caption, **extra)


def learned_file_id(sent: object) -> str | None:
    """The file id of the photo or video in a sent message, for reuse by the same bot."""
    photos = getattr(sent, "photo", None)
    if photos:
        return str(photos[-1].file_id)
    video = getattr(sent, "video", None)
    return str(video.file_id) if video is not None else None


async def _remember_file_id(session: AsyncSession, log_id: int, token: str, file_id: str) -> None:
    """Keep the bot's file id so later recipients reuse it instead of uploading the file again."""
    await session.execute(
        update(BroadcastLog).where(*_owned(log_id, token)).values(media_file_id=file_id[:256])
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def prune_broadcast_uploads(session: AsyncSession) -> int:
    """Remove stored uploads that no queued or running broadcast still has to upload."""
    rows = (
        await session.execute(
            select(BroadcastLog.shop_id, BroadcastLog.media_file)
            .where(BroadcastLog.status.in_(ACTIVE_STATUSES), BroadcastLog.media_file.is_not(None),
                   BroadcastLog.media_file_id.is_(None))
            .limit(500)
        )
    ).all()
    in_use = {(int(shop_id) if shop_id is not None else None, str(name)) for shop_id, name in rows}
    # The same folders hold the uploads of scheduled channel posts (channel_posts); those are kept until sent.
    posts = (
        await session.execute(
            select(ChannelPost.shop_key, ChannelPost.media_file)
            .where(ChannelPost.status.in_(("scheduled", "sending")), ChannelPost.media_file.is_not(None))
            .limit(500)
        )
    ).all()
    in_use |= {(int(key) or None, str(name)) for key, name in posts}
    return await asyncio.to_thread(prune_uploads, in_use)


async def _back_off(session: AsyncSession, log_id: int, token: str, seconds: int) -> None:
    """Telegram asked to wait; nothing was delivered, so the user is retried after the pause."""
    await session.execute(
        update(BroadcastLog).where(BroadcastLog.id == log_id, BroadcastLog.lock_token == token)
        .values(inflight_id=None, lock_token=None, locked_until=datetime.now(timezone.utc) + timedelta(seconds=max(1, seconds)))
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def _finish(session: AsyncSession, log_id: int, token: str) -> None:
    await session.execute(
        update(BroadcastLog).where(*_owned(log_id, token))
        .values(status=STATUS_DONE, completed_at=datetime.now(timezone.utc), inflight_id=None)
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def _release(session: AsyncSession, log_id: int, token: str) -> None:
    await session.execute(
        update(BroadcastLog).where(BroadcastLog.id == log_id, BroadcastLog.lock_token == token)
        .values(lock_token=None, locked_until=None).execution_options(synchronize_session=False)
    )
    await session.commit()


@dataclass(slots=True)
class _Job:
    """What one batch of a leased broadcast needs from its row."""

    spec: AudienceSpec
    tenant: int | None
    body: str
    buttons: str | None
    cursor: int
    total: int
    progress: int
    retry: RetrySource
    media: BroadcastMedia | None = None
    share_buttons: bool = False
    takes_variables: bool = False

    def clauses(self) -> list[ColumnElement[bool]]:
        return recipient_clauses(self.spec, shop_id=self.tenant, retry=self.retry)


async def _recount(session: AsyncSession, log_id: int, token: str, job: _Job) -> int:
    """A scheduled broadcast's audience as it is when sending starts (a shop's still capped); saved as its total."""
    total = int(await session.scalar(select(func.count()).select_from(BotUser).where(*job.clauses())) or 0)
    if job.tenant is not None:
        total = min(total, RECIPIENT_LIMIT)
    await session.execute(
        update(BroadcastLog).where(*_owned(log_id, token)).values(total=total).execution_options(synchronize_session=False)
    )
    await session.commit()
    return total


async def _load_job(session: AsyncSession, log_id: int, token: str) -> _Job | None:
    """The leased broadcast's state; None (and the broadcast marked failed) when its audience cannot be read."""
    row = (
        await session.execute(
            select(
                BroadcastLog.audience, BroadcastLog.audience_spec, BroadcastLog.text, BroadcastLog.cursor_id,
                BroadcastLog.shop_id, BroadcastLog.total, BroadcastLog.ok_count, BroadcastLog.fail_count,
                BroadcastLog.review_count, BroadcastLog.buttons, BroadcastLog.retry_of_id, BroadcastLog.retry_unknown,
                BroadcastLog.send_after, BroadcastLog.media_kind, BroadcastLog.media_file_id, BroadcastLog.media_file,
                BroadcastLog.share_buttons, BroadcastLog.is_html,
            ).where(BroadcastLog.id == log_id)
        )
    ).one()
    tenant = int(row.shop_id) if row.shop_id is not None else None
    try:
        spec = load_spec(row.audience_spec, row.audience, shop_id=tenant)
    except StoredAudienceError:
        # Sending to a guessed audience could reach people the sender never chose; stop the message instead.
        logger.warning("broadcast %s: saved audience cannot be read; marking failed", log_id, exc_info=True)
        await mark_broadcast_failed(session, log_id, shop_id=tenant)
        return None
    job = _Job(
        spec=spec, tenant=tenant, body=outgoing_html(row), buttons=row.buttons, cursor=int(row.cursor_id), total=int(row.total),
        progress=int(row.ok_count) + int(row.fail_count) + int(row.review_count),
        retry=RetrySource(row.retry_of_id, bool(row.retry_unknown)),
        media=media_from_row(row.media_kind, row.media_file_id, row.media_file),
        share_buttons=bool(row.share_buttons),
        # A row written before tags and variables is sent as it was typed.
        takes_variables=bool(row.is_html),
    )
    if row.send_after is not None and job.progress == 0 and job.cursor == 0:
        job.total = await _recount(session, log_id, token, job)
    return job


async def process_broadcast_batch(
    session: AsyncSession, log_id: int, bot: Bot, *, batch_size: int = BATCH_SIZE, delay: float = SEND_DELAY_SECONDS
) -> bool:
    """Send the next batch. Returns True while the broadcast may have more to send."""
    token = await _take_lease(session, int(log_id))
    if token is None:
        return False
    keep_going = True
    try:
        await _settle_crashed_send(session, log_id, token)
        job = await _load_job(session, log_id, token)
        if job is None:
            return False
        if job.progress >= job.total:
            await _finish(session, log_id, token)
            return False
        take = max(1, min(int(batch_size), 500, job.total - job.progress))
        recipients = (
            await session.execute(
                select(BotUser.id, BotUser.telegram_id)
                .where(*job.clauses(), BotUser.id > job.cursor)
                .order_by(BotUser.id)
                .limit(take)
            )
        ).all()
        tenant = job.tenant
        message = await _outgoing(session, job, bot)
        if message is None:
            logger.warning("broadcast %s: its uploaded media file is gone; marking failed", log_id)
            await mark_broadcast_failed(session, log_id, shop_id=tenant)
            return False
        bodies = await _personal_bodies(session, job, [int(user_id) for user_id, _ in recipients])
        for user_id, telegram_id in recipients:
            message = replace(message, body=bodies.get(int(user_id), job.body))
            if not await _mark_inflight(session, log_id, token, int(user_id)):
                return False
            try:
                result, file_id = await _send(bot, telegram_id, message)
            except TelegramRetryAfter as exc:
                await _back_off(session, log_id, token, exc.retry_after)
                return True
            except Exception:
                # The message may or may not have been delivered; never send it again blindly.
                logger.warning("broadcast %s: unknown outcome for user %s", log_id, user_id, exc_info=True)
                result, file_id = SendResult(OUTCOME_UNKNOWN, KIND_UNKNOWN), None
            await _record(session, log_id, token, int(user_id), result, shop_id=tenant)
            if file_id:
                await _remember_file_id(session, log_id, token, file_id)
                message = replace(message, media=BroadcastMedia(kind=message.media.kind, file_id=file_id), upload=None)
            if delay:
                await asyncio.sleep(delay)
        if len(recipients) < take:
            await _finish(session, log_id, token)
            keep_going = False
        return keep_going
    finally:
        await _release(session, log_id, token)


async def broadcast_keyboard(
    session: AsyncSession, bot: Bot, stored: str | None, *, shop_id: int | None, share: bool
) -> list[list[InlineKeyboardButton]]:
    """The buttons of a broadcast: callback buttons, or for a shareable one links that open ``bot``.

    A bot without a username cannot build those links, so its message keeps the callback buttons.
    """
    if share and stored:
        # Only reads came before: end that transaction so none stays open while getMe may reach Telegram.
        await session.commit()
        try:
            username = (await bot.me()).username
            return await stored_share_keyboard(session, stored, shop_id=shop_id, bot_username=username)
        except ValueError:
            logger.warning("broadcast buttons not shareable for tenant %s: the bot has no username", shop_id)
    return await stored_keyboard(session, stored, shop_id=shop_id)


async def _personal_bodies(session: AsyncSession, job: _Job, user_ids: list[int]) -> dict[int, str]:
    """The text of each recipient of this batch, its variables filled; empty when the text is sent as it is."""
    if not job.takes_variables:
        return {}
    limit = text_limit(with_media=job.media is not None, default=TELEGRAM_TEXT_MAX)
    return await personal_bodies(session, job.body, user_ids, shop_id=job.tenant, limit=limit)


async def _outgoing(session: AsyncSession, job: _Job, bot: Bot) -> OutgoingMessage | None:
    """The message of one broadcast; ``None`` when its media can be neither reused nor uploaded."""
    keyboard = await broadcast_keyboard(session, bot, job.buttons, shop_id=job.tenant, share=job.share_buttons)
    markup = InlineKeyboardMarkup(inline_keyboard=keyboard) if keyboard else None
    upload = None
    if job.media is not None and not job.media.file_id:
        upload = await asyncio.to_thread(stored_path, job.media.file_name, shop_id=job.tenant)
        if upload is None:
            return None
    return OutgoingMessage(body=job.body, markup=markup, media=job.media, upload=upload)


async def run_broadcast_worker(session_factory, bot: Bot, *, budget_seconds: float = TICK_BUDGET_SECONDS) -> None:
    """One scheduler tick: advance each active broadcast until the time budget is used."""
    async with session_factory() as session:
        jobs = await active_broadcast_jobs(session)
        try:
            await prune_broadcast_uploads(session)
        except OSError:
            logger.warning("broadcast media prune failed", exc_info=True)
    deadline = time.monotonic() + budget_seconds
    for log_id, shop_id in jobs:
        send_bot, should_close = bot, False
        try:
            if shop_id is not None:
                # Lazy import: reseller_bots pulls secret/token helpers this module does not need at import.
                from app.services.reseller_bots import open_notify_bot_for_reseller

                async with session_factory() as session:
                    send_bot, should_close = await open_notify_bot_for_reseller(session, shop_id)
                if send_bot is None:
                    logger.warning(
                        "broadcast %s: shop %s has no usable bot; marking failed",
                        log_id,
                        shop_id,
                    )
                    async with session_factory() as session:
                        await mark_broadcast_failed(session, log_id, shop_id=shop_id)
                    continue
            while time.monotonic() < deadline:
                async with session_factory() as session:
                    try:
                        more = await process_broadcast_batch(session, log_id, send_bot)
                    except Exception:
                        logger.exception("broadcast batch failed id=%s", log_id)
                        break
                if not more:
                    break
        finally:
            if should_close and send_bot is not None:
                await send_bot.session.close()
