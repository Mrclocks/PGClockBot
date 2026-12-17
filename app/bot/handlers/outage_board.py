"""«🚨 گزارش قطعی» in the admin's daily operations: the incident board and «رفع شد» from Telegram.

Staff see every open incident with its customer count, also before it reaches the alert
threshold, open one for its operators and provinces, and mark it fixed. Every tap re-resolves the
staff member's shop and the ``outage_reports`` permission (``outage_review.review_scope``); an
incident id from the callback is looked up inside that scope only. Resolving goes through
``resolve_incident``, which claims the incident, so a repeated tap never notifies twice.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.admin_menu_entries import SUPPORT_HUB_CALLBACK
from app.bot import keyboards as kb
from app.bot.handlers.outage_review import review_scope
from app.bot.outage_board_entries import OUTAGE_BOARD_CALLBACK
from app.bot.reseller_hub_groups import RESELLER_HOME_CALLBACK
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.numbers import to_fa_digits
from app.services.outage_board_view import BoardEntry, board_entries, board_rich, board_text
from app.services.outage_reports import (
    STATUS_RESOLVED,
    OutageError,
    incident_alert_card,
    incident_board,
    incident_for_scope,
    incident_stats_many,
    resolve_incident,
    scope_policy,
)

router = Router(name="outage_board")

ADMIN_OPS_CALLBACK = SUPPORT_HUB_CALLBACK
INCIDENT_PATTERN = r"^ogb:[vx]:\d{1,9}$"


def _board_markup(entries: list[BoardEntry], *, scope: int | None) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=entry.button_text, callback_data=f"ogb:v:{entry.incident_id}")] for entry in entries]
    rows.append([InlineKeyboardButton(text="🔄 به‌روزرسانی", callback_data=OUTAGE_BOARD_CALLBACK)])
    rows.append([kb.back_button(None, ADMIN_OPS_CALLBACK if scope is None else RESELLER_HOME_CALLBACK)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _incident_markup(incident_id: int, *, resolved: bool) -> InlineKeyboardMarkup:
    actions = [InlineKeyboardButton(text="🔄 آمار تازه", callback_data=f"ogb:v:{incident_id}")]
    if not resolved:
        actions.append(InlineKeyboardButton(text="✅ رفع شد", callback_data=f"ogb:x:{incident_id}", style="success"))
    return InlineKeyboardMarkup(inline_keyboard=[actions, [kb.back_button(None, OUTAGE_BOARD_CALLBACK)]])


async def _allowed_scope(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, *, is_reseller_bot: bool,
    reseller_owner_id: int | None,
) -> tuple[bool, int | None]:
    allowed, scope = await review_scope(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not allowed:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
    return allowed, scope


@router.callback_query(F.data == OUTAGE_BOARD_CALLBACK)
async def outage_board(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    allowed, scope = await _allowed_scope(
        callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not allowed:
        return
    await callback.answer()
    board = await incident_board(session, scope)
    if callback.message:
        await safe_edit_text(
            callback.message,
            board_text(board),
            reply_markup=_board_markup(board_entries(board), scope=scope),
            rich_message=board_rich(board),
        )


@router.callback_query(F.data.regexp(INCIDENT_PATTERN))
async def outage_board_incident(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    """``v`` shows one incident with fresh counts; ``x`` marks it fixed first."""
    _, action, raw_id = (callback.data or "").split(":")
    allowed, scope = await _allowed_scope(
        callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not allowed:
        return
    note = ""
    if action == "x":
        try:
            result = await resolve_incident(session, int(raw_id), scope=scope)
        except OutageError as exc:
            await callback.answer(str(exc), show_alert=True)
            return
        note = f"ثبت شد؛ به {to_fa_digits(result.notified)} مشتری خبر داده می‌شود." if result.notified else "ثبت شد."
    incident = await incident_for_scope(session, int(raw_id), scope)
    if incident is None:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    stats = (await incident_stats_many(session, [incident.id]))[incident.id]
    window = (await scope_policy(session, scope)).window_minutes
    await callback.answer(note or None)
    if callback.message:
        card = incident_alert_card(incident, stats, window_minutes=window)
        await safe_edit_text(
            callback.message,
            card.text(),
            reply_markup=_incident_markup(incident.id, resolved=incident.status == STATUS_RESOLVED),
            rich_message=card.rich(),
        )
