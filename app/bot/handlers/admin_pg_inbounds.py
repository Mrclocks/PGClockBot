"""PasarGuard inbounds in the bot, read-only."""

from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.pg_entries import PG_HUB_CALLBACK, PG_INBOUNDS_CALLBACK
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services.bot_pg_page_authz import authorize_bot_pg_page
from app.services.formatting import format_message
from app.services.pg_inbound_list import InboundRow, load_inbounds
from app.services.redact import user_safe_error

logger = logging.getLogger(__name__)
router = Router(name="admin_pg_inbounds")

LIST_LIMIT = 40


def inbound_line(row: InboundRow) -> str:
    parts = [part for part in (row.protocol, row.network, row.security) if part]
    detail = f" — {html.escape(' · '.join(parts))}" if parts else ""
    return f"• <code>{html.escape(row.tag)}</code>{detail}"


@router.callback_query(F.data == PG_INBOUNDS_CALLBACK)
async def show_inbounds(
    callback: CallbackQuery, db_user: BotUser, session: AsyncSession | None = None,
    is_reseller_bot: bool = False, reseller_profile_id: int | None = None, reseller_owner_id: int | None = None,
) -> None:
    gate = await authorize_bot_pg_page(
        session, db_user=db_user, page="pg_inbounds", owner_only=False, callback_data=callback.data,
        is_reseller_bot=is_reseller_bot, reseller_profile_id=reseller_profile_id, reseller_owner_id=reseller_owner_id,
    )
    if not gate.allowed or gate.pg_client is None:
        await callback.answer(gate.user_message, show_alert=True)
        return
    try:
        lines = [inbound_line(row) for row in await load_inbounds(gate.pg_client)]
    except Exception as exc:  # noqa: BLE001 - the panel may be down; staff gets a safe message
        logger.warning("bot pg inbounds failed", exc_info=True)
        await callback.answer(user_safe_error(exc, fallback="خطا در ارتباط با پاسارگارد"), show_alert=True)
        return
    await callback.answer()
    body = "\n".join(lines[:LIST_LIMIT]) or "موردی پیدا نشد."
    if len(lines) > LIST_LIMIT:
        body += f"\n… و {len(lines) - LIST_LIMIT} مورد دیگر (در وب‌پنل)"
    if callback.message:
        markup = InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(None, PG_HUB_CALLBACK)]])
        await safe_edit_text(callback.message, format_message("📡 اینباندها", body), reply_markup=markup)
