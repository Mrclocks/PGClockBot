"""Buttons under a staff outage alert: «آمار تازه» redraws it, «رفع شد» resolves the incident.

Both act on the alert itself (it is a record of the incident, never turned into another screen).
Every tap re-resolves the staff member's shop and the ``outage_reports`` permission; the incident
id in the callback is only looked up inside that shop (the platform Owner acts on the platform's).
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.auth import require_bot_owner
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.numbers import to_fa_digits
from app.services.outage_alerts import alert_markup
from app.services.outage_reports import (
    STATUS_RESOLVED,
    OutageError,
    incident_alert_card,
    incident_for_scope,
    incident_stats_many,
    resolve_incident,
    scope_policy,
)
from app.services.reseller_access import load_reseller_actor
from app.services.resellers import has_bot_perm

router = Router(name="outage_review")

PERMISSION = "outage_reports"


async def review_scope(
    session: AsyncSession, db_user: BotUser, *, is_reseller_bot: bool, reseller_owner_id: int | None
) -> tuple[bool, int | None]:
    """(allowed, scope): a shop operator with the permission acts on their shop, the Owner on the platform."""
    owner_id, profile = await load_reseller_actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if owner_id and profile:
        return has_bot_perm(profile, PERMISSION), owner_id
    if is_reseller_bot:
        return False, None
    return await require_bot_owner(session, db_user, is_reseller_bot=False, notify=False), None


async def _redraw(callback: CallbackQuery, session: AsyncSession, incident_id: int, scope: int | None) -> bool:
    incident = await incident_for_scope(session, incident_id, scope)
    if incident is None:
        return False
    stats = (await incident_stats_many(session, [incident.id]))[incident.id]
    window = (await scope_policy(session, scope)).window_minutes
    card = incident_alert_card(incident, stats, window_minutes=window)
    await safe_edit_text(
        callback.message,
        card.text(),
        reply_markup=alert_markup(incident.id, resolved=incident.status == STATUS_RESOLVED),
        rich_message=card.rich(),
    )
    return True


@router.callback_query(F.data.regexp(r"^oga:[rx]:\d{1,9}$"))
async def outage_alert_action(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    _, action, raw_id = (callback.data or "").split(":")
    allowed, scope = await review_scope(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not allowed:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    note = ""
    if action == "x":
        try:
            result = await resolve_incident(session, int(raw_id), scope=scope)
        except OutageError as exc:
            await callback.answer(str(exc), show_alert=True)
            return
        note = f"ثبت شد؛ به {to_fa_digits(result.notified)} مشتری خبر داده می‌شود." if result.notified else "ثبت شد."
    if not await _redraw(callback, session, int(raw_id), scope):
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer(note or None)
