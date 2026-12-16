"""Bot: stop every customer action on a service staff turned off, before any other handler sees it.

Each action also refuses a held service in its own service function; this gate makes the refusal
uniform (one alert with the same text) for actions that only read, such as the link, QR code or
connection guide. It answers only for the customer's own service; anything else passes through to
the real handler, which does its own ownership check.
"""

from __future__ import annotations

import re

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.types import CallbackQuery
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, UserService
from app.services.service_hold_guard import SERVICE_HELD_REFUSAL, is_service_admin_held

router = Router(name="service_hold_gate")

# The card itself, the list and the way back from a QR stay open: they show the hold.
OPEN_ACTIONS = frozenset({"view", "list", "qrback", "qrdel"})
_ACTION = re.compile(r"^svc:([a-z]{1,16}):(\d{1,10})(?::|$)")
_OTHER = (
    re.compile(r"^guide:svc:(\d{1,10})$"),
    re.compile(r"^loy:redeemsvc:\d{1,10}:(\d{1,10})$"),
)


def held_target_service_id(data: str | None) -> int | None:
    """The service id a customer action callback acts on, or None for screens that stay open."""
    text = data or ""
    match = _ACTION.match(text)
    if match:
        return None if match.group(1) in OPEN_ACTIONS else int(match.group(2))
    for pattern in _OTHER:
        found = pattern.match(text)
        if found:
            return int(found.group(1))
    return None


@router.callback_query(F.data.regexp(r"^(svc|guide|loy):"))
async def refuse_held_service(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    service_id = held_target_service_id(callback.data)
    if service_id is None:
        raise SkipHandler()
    owner = await session.scalar(select(UserService.bot_user_id).where(UserService.id == service_id))
    if owner is None or int(owner) != int(db_user.id) or not await is_service_admin_held(session, service_id):
        raise SkipHandler()
    await callback.answer(SERVICE_HELD_REFUSAL, show_alert=True)
