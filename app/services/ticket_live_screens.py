"""Ticket conversation screens open right now, so the other side's new message updates them.

The bot keeps its conversation state in memory (``MemoryStorage``), so this registry lives in the
same process and for as long. A screen counts as open while its viewer was active on it in the last
``LIVE_SECONDS``. A staff screen (``STAFF``) is edited in place when the customer writes, instead of
that chat getting a separate notice; editing makes no sound. A customer screen (``CUSTOMER``) gets a
staff answer the same way, or is sent again at the bottom so the answer arrives with a sound.

The bot layer registers how each kind of screen is drawn (``set_renderer``); this module only
decides which screens to redraw and does it.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

LIVE_SECONDS = 15 * 60
# Bounds the registry: an entry is added per staff chat, and stale ones are dropped when it is full.
REGISTRY_LIMIT = 5000

STAFF = "staff"
CUSTOMER = "customer"

Renderer = Callable[[AsyncSession, int, int], Awaitable[tuple[str, InlineKeyboardMarkup] | None]]


@dataclass(slots=True)
class LiveScreen:
    ticket_id: int
    message_id: int
    viewer_tg: int
    active_at: float
    kind: str = STAFF


_screens: dict[tuple[int, int], LiveScreen] = {}
_renderers: dict[str, Renderer] = {}


def set_renderer(renderer: Renderer, *, kind: str = STAFF) -> None:
    """``renderer(session, ticket_id, viewer_tg)`` returns the screen's text and buttons, or None when it is gone."""
    _renderers[kind] = renderer


def _drop_stale(now: float) -> None:
    for key in [k for k, screen in _screens.items() if now - screen.active_at > LIVE_SECONDS]:
        del _screens[key]


def watch(*, bot_id: int, chat_id: int, ticket_id: int, message_id: int, viewer_tg: int, kind: str = STAFF) -> None:
    """This chat shows the ticket's screen in ``message_id`` and its staff member is active on it."""
    now = time.monotonic()
    if len(_screens) >= REGISTRY_LIMIT:
        _drop_stale(now)
    if len(_screens) >= REGISTRY_LIMIT:
        return
    _screens[(int(bot_id), int(chat_id))] = LiveScreen(int(ticket_id), int(message_id), int(viewer_tg), now, kind)


def unwatch(*, bot_id: int, chat_id: int) -> None:
    """The chat no longer shows a screen that may be redrawn (it left it, or the screen became another panel)."""
    _screens.pop((int(bot_id), int(chat_id)), None)


def watching(
    bot_id: int, chat_id: int, ticket_id: int, now: float | None = None, *, kind: str = STAFF
) -> LiveScreen | None:
    screen = _screens.get((int(bot_id), int(chat_id)))
    moment = time.monotonic() if now is None else now
    if screen is None or screen.kind != kind or screen.ticket_id != int(ticket_id):
        return None
    return None if moment - screen.active_at > LIVE_SECONDS else screen


async def refresh_screens(
    bot: Bot, session: AsyncSession, ticket_id: int, chat_ids: Iterable[int], *, kind: str = STAFF
) -> set[int]:
    """Redraw the ticket's open screen in each of ``chat_ids``; returns the chats that were redrawn."""
    refreshed: set[int] = set()
    renderer = _renderers.get(kind)
    if renderer is None:
        return refreshed
    for chat_id in {int(c) for c in chat_ids}:
        screen = watching(int(bot.id), chat_id, ticket_id, kind=kind)
        if screen is None:
            continue
        drawn = await renderer(session, int(ticket_id), screen.viewer_tg)
        if drawn is None:
            continue
        text, markup = drawn
        try:
            await bot.edit_message_text(text=text, chat_id=chat_id, message_id=screen.message_id, reply_markup=markup)
        except TelegramAPIError:
            # Deleted or turned into another panel: send this chat the usual notice instead.
            logger.debug("live ticket screen could not be redrawn chat=%s", chat_id, exc_info=True)
            unwatch(bot_id=int(bot.id), chat_id=chat_id)
            continue
        refreshed.add(chat_id)
    return refreshed


async def resend_screen(bot: Bot, session: AsyncSession, ticket_id: int, chat_id: int, *, kind: str) -> Message | None:
    """Send the chat's open screen of the ticket again at the bottom and remove the old one.

    Returns the new screen, or None when the chat has no such screen open (or it could not be sent).
    """
    screen = watching(int(bot.id), chat_id, ticket_id, kind=kind)
    renderer = _renderers.get(kind)
    if screen is None or renderer is None:
        return None
    drawn = await renderer(session, int(ticket_id), screen.viewer_tg)
    if drawn is None:
        return None
    text, markup = drawn
    try:
        sent = await bot.send_message(chat_id, text, reply_markup=markup)
    except TelegramAPIError:
        logger.warning("live ticket screen could not be sent chat=%s", chat_id, exc_info=True)
        return None
    try:
        await bot.delete_message(chat_id, screen.message_id)
    except TelegramAPIError:
        logger.debug("old ticket screen already gone chat=%s", chat_id, exc_info=True)
    screen.message_id = int(sent.message_id)
    return sent
