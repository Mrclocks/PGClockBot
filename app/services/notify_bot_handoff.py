"""Reopen in the main bot a notice the notification bot sent without its buttons.

The notification bot handles no taps, so the action buttons of a notice it sends would do nothing
there. Instead the notice keeps its link buttons and gets one more: «باز کردن در ربات اصلی», a
``t.me/<main bot>?start=nb_<token>`` link. The token is random (``secrets``), names one saved row and
expires; opening it in the main bot sends the same notice again with its original buttons, whose
handlers check permission as usual, and only to one of the admins it was sent to.
"""
from __future__ import annotations

import json
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import NotifyBotHandoff

logger = logging.getLogger(__name__)

START_PREFIX = "nb_"
# Telegram start parameters: at most 64 characters of A-Z a-z 0-9 _ -.
START_PATTERN = r"^nb_[A-Za-z0-9_-]{16,32}$"
TOKEN_BYTES = 16
HANDOFF_TTL = timedelta(days=7)
PURGE_LIMIT = 500
OPEN_LABEL = "↗️ باز کردن در ربات اصلی"
EXPIRED_TEXT = "این لینک منقضی شده یا برای شما نیست."


@dataclass(frozen=True, slots=True)
class Handoff:
    text: str
    markup: InlineKeyboardMarkup


def has_tap_buttons(markup: InlineKeyboardMarkup | None) -> bool:
    """True when ``markup`` has a button that needs the main bot to answer it."""
    return bool(markup) and any(not button.url for row in markup.inline_keyboard for button in row)


def link_rows(markup: InlineKeyboardMarkup | None) -> list[list[InlineKeyboardButton]]:
    if markup is None:
        return []
    rows = [[button for button in row if button.url] for row in markup.inline_keyboard]
    return [row for row in rows if row]


def open_link(bot_username: str, token: str) -> str:
    return f"https://t.me/{bot_username}?start={START_PREFIX}{token}"


def handoff_markup(markup: InlineKeyboardMarkup | None, *, bot_username: str, token: str) -> InlineKeyboardMarkup:
    """The link buttons of ``markup`` and, last, the button that reopens the notice in the main bot."""
    opener = [InlineKeyboardButton(text=OPEN_LABEL, url=open_link(bot_username, token))]
    return InlineKeyboardMarkup(inline_keyboard=[*link_rows(markup), opener])


async def create_handoff(
    session: AsyncSession, *, text: str, markup: InlineKeyboardMarkup, recipients: list[int], now: datetime | None = None
) -> str:
    """Save the notice for its recipients and return the token of its link; expired rows are purged."""
    now = now or datetime.now(timezone.utc)
    expired = select(NotifyBotHandoff.id).where(NotifyBotHandoff.expires_at < now).limit(PURGE_LIMIT)
    await session.execute(delete(NotifyBotHandoff).where(NotifyBotHandoff.id.in_(expired)))
    token = secrets.token_urlsafe(TOKEN_BYTES)[:32]
    session.add(NotifyBotHandoff(
        token=token, text=text, markup=markup.model_dump_json(exclude_none=True),
        recipients=json.dumps(sorted({int(chat) for chat in recipients})), expires_at=now + HANDOFF_TTL,
    ))
    await session.commit()
    return token


async def open_handoff(
    session: AsyncSession, token: str, *, telegram_id: int, now: datetime | None = None
) -> Handoff | None:
    """The notice behind ``token`` when it has not expired and ``telegram_id`` was one of its recipients."""
    now = now or datetime.now(timezone.utc)
    row = await session.scalar(
        select(NotifyBotHandoff).where(NotifyBotHandoff.token == token, NotifyBotHandoff.expires_at > now)
    )
    if row is None or int(telegram_id) not in set(json.loads(row.recipients)):
        return None
    return Handoff(row.text, InlineKeyboardMarkup.model_validate_json(row.markup))
