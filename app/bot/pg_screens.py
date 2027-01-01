"""Showing a PasarGuard screen of the bot: one place that turns every known failure into a safe alert."""

from __future__ import annotations

import html
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

import httpx
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from app.bot import keyboards as kb
from app.bot.handlers.action_reason import ask_reason, take_reason
from app.bot.pg_actor import PgContext
from app.bot.tg_utils import safe_edit_text
from app.services import bot_feedback_texts as feedback
from app.services.db_safe import rollback_quiet
from app.services.pg_action_errors import PANEL_FAILURES, panel_error_text
from app.services.redact import redact

logger = logging.getLogger(__name__)

ALERT_MAX = 190
ROOT = "pgx"
Rows = list[list[InlineKeyboardButton]]


@dataclass(frozen=True, slots=True)
class Screen:
    """An escaped text with its buttons; ``back`` is the last row."""

    text: str
    rows: Rows
    back: str


def safe_alert(exc: Exception) -> str:
    return redact(panel_error_text(exc), limit=ALERT_MAX)


async def answer_tap(callback: CallbackQuery, alert: str = "") -> None:
    """Answer a tap after a panel call; Telegram may no longer take it, and the screen must still follow.

    The panel may need up to its 30 second timeout, longer than Telegram keeps a tap open. An alert that can no
    longer be shown is sent as a message.
    """
    try:
        await callback.answer(alert or None, show_alert=bool(alert))
    except TelegramBadRequest:
        logger.debug("a slow tap could not be answered", exc_info=True)
        if alert and callback.message:
            await callback.message.answer(html.escape(alert))


def button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


def titled(title: str, lines: Iterable[str]) -> str:
    return "\n".join([f"<b>{html.escape(title)}</b>", "", *lines])


def line(label: str, value: object) -> str:
    return f"• {html.escape(label)}: <b>{html.escape(str(value))}</b>"


def callback_ids(callback: CallbackQuery, count: int) -> tuple[int, ...] | None:
    """The numbers at the end of the data, or ``None`` for data no button of ours has."""
    parts = (callback.data or "").split(":")[-count:]
    if not all(part.isascii() and part.isdigit() and len(part) <= 10 for part in parts):
        return None
    return tuple(map(int, parts))


async def _draw(callback: CallbackQuery, screen: Screen) -> None:
    if callback.message:
        markup = InlineKeyboardMarkup(inline_keyboard=[*screen.rows, [kb.back_button(None, screen.back)]])
        await safe_edit_text(callback.message, screen.text, reply_markup=markup)


async def show(callback: CallbackQuery, ctx: PgContext, count: int, build: Callable[..., Awaitable[Screen]]) -> None:
    """Draw ``build(ctx, *ids)`` with the ids of the tapped button."""
    ids = callback_ids(callback, count) if count else ()
    if ids is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    try:
        screen = await build(ctx, *ids)
    except PANEL_FAILURES as exc:
        await rollback_quiet(ctx.session)
        await answer_tap(callback, safe_alert(exc))
        return
    await answer_tap(callback)
    await _draw(callback, screen)


async def act_with_reason(
    callback: CallbackQuery, ctx: PgContext, count: int, *, label: str | Callable[[Any], str], back: Callable[..., str],
    check: Callable[..., Awaitable[object]], act: Callable[..., Awaitable[str]],
) -> None:
    """Run ``act(ctx, *ids, reason)`` once per typed reason; ``check`` refuses before a reason is asked for.

    ``label`` names the reason; a function builds it from what ``check`` returned.
    """
    ids = callback_ids(callback, count)
    if ids is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    # Taken before the panel is called, so a second tap meanwhile asks again instead of repeating the action.
    reason = await take_reason(ctx.state, callback)
    try:
        if reason is None:
            checked = await check(ctx, *ids)
            await ask_reason(callback, ctx.state, label=label if isinstance(label, str) else label(checked))
            return
        done = await act(ctx, *ids, reason)
    except PANEL_FAILURES as exc:
        await rollback_quiet(ctx.session)
        if not isinstance(exc, httpx.HTTPError):
            await answer_tap(callback, safe_alert(exc))
            return
        # The change may have been made: the words stay on the screen, not in a passing alert.
        await answer_tap(callback)
        await _draw(callback, Screen(html.escape(safe_alert(exc)), [], back(*ids)))
        return
    await answer_tap(callback)
    await _draw(callback, Screen(f"✅ {html.escape(done)}", [], back(*ids)))
