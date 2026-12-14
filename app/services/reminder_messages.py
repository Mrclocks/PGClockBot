"""Reminders the background jobs send to customers, so they do not pile up in the chat.

A job reminder (a staff-action notice, a cleanup warning, a first-use or first-connection message,
a win-back coupon) is sent outside any update, so the chat cleanup never saw it. Two rules keep the
chat tidy:

* a reminder with a ``replace_key`` replaces the previous one of the same key in the same chat
  (``replaceable_notices``): a second warning about the same service removes the first;
* every reminder is remembered here, and the customer's next interaction with the bot deletes it
  together with the other temporary messages (``app.bot.chat_cleanup``), while the bot's chat
  cleanup is on.

The list is per process and bounded; a reminder sent before a restart simply stays in the chat.
"""
from __future__ import annotations

import logging
import time
from collections import OrderedDict

from aiogram import Bot
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.replaceable_notices import replace_notices

logger = logging.getLogger(__name__)

# Telegram refuses to delete a message older than 48 hours; stay clear of the edge.
DELETE_WINDOW_SECONDS = 47 * 3600
REMINDERS_PER_CHAT = 20
TRACKED_CHATS = 20_000
REPLACE_KEY_MAX = 64

ChatKey = tuple[int, int]
_reminders: OrderedDict[ChatKey, dict[int, float]] = OrderedDict()


def note_reminder(key: ChatKey, message_id: int) -> None:
    """Remember a reminder in this chat; the oldest chats and reminders are dropped past the bounds."""
    held = _reminders.pop(key, {})
    held[int(message_id)] = time.monotonic()
    while len(held) > REMINDERS_PER_CHAT:
        held.pop(next(iter(held)))
    _reminders[key] = held
    while len(_reminders) > TRACKED_CHATS:
        _reminders.popitem(last=False)


def forget_reminder(key: ChatKey, message_id: int) -> None:
    """Forget one reminder (already deleted or closed by hand)."""
    held = _reminders.get(key)
    if held is None:
        return
    held.pop(int(message_id), None)
    if not held:
        _reminders.pop(key, None)


def take_reminders(key: ChatKey, *, keep: set[int] | frozenset[int] = frozenset()) -> list[int]:
    """The reminders of this chat that may still be deleted, now forgotten; ``keep`` stays on screen."""
    held = _reminders.pop(key, None)
    if not held:
        return []
    now = time.monotonic()
    return [mid for mid, at in held.items() if mid not in keep and now - at < DELETE_WINDOW_SECONDS]


def replace_key(kind: str, subject: int | str | None) -> str | None:
    """The key that makes reminders of ``kind`` about ``subject`` replace each other; None without a subject."""
    return None if subject is None else f"rem:{kind}:{subject}"[:REPLACE_KEY_MAX]


def remember_reminder(bot: Bot, sent: Message | None) -> None:
    """A job just sent ``sent`` to a customer: the customer's next interaction deletes it."""
    if isinstance(sent, Message) and getattr(sent, "chat", None) is not None:
        note_reminder((int(bot.id), int(sent.chat.id)), int(sent.message_id))


async def track_reminder(session: AsyncSession, bot: Bot, sent: Message | None, *, key: str | None = None) -> None:
    """Like ``remember_reminder``, and the previous reminder of ``key`` in the same chat is retired first."""
    if not isinstance(sent, Message) or getattr(sent, "chat", None) is None:
        return
    if key:
        await replace_notices(session, bot, key, [sent])
    remember_reminder(bot, sent)
