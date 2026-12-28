"""Owner bot: read again from PasarGuard the capacities that were saved as zero («همگام‌سازی ظرفیت» of the web)."""

from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.auth import require_bot_owner_handler
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services.db_safe import rollback_quiet
from app.services.reseller_capacity_repair import repair_current_capacity_snapshots, repair_summary

logger = logging.getLogger(__name__)
router = Router(name="representative-capacity")

ROOT = "adm:repcap"
RUN = f"{ROOT}:run"
SCREEN = ("resellers", "capacity")
BACK = f"adm:st:sub:{SCREEN[0]}:{SCREEN[1]}"
LABEL = "🔄 همگام‌سازی ظرفیت"
QUESTION = (
    f"<b>{LABEL}</b>\n\nظرفیت نمایندگانی که صفر ثبت شده دوباره از پاسارگارد خوانده شود؟ "
    "در پاسارگارد چیزی عوض نمی‌شود."
)
FAILED = "⚠️ همگام‌سازی انجام نشد؛ کمی بعد دوباره تلاش کنید."


def capacity_rows(sec_id: str, sub_id: str) -> list[list[InlineKeyboardButton]]:
    """The button under the «پلن و تمدید» settings of representatives; nothing on other screens."""
    return [[InlineKeyboardButton(text=LABEL, callback_data=ROOT)]] if (sec_id, sub_id) == SCREEN else []


@router.callback_query(F.data == ROOT)
@require_bot_owner_handler
async def ask_sync(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    await callback.answer()
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 همگام‌سازی", callback_data=RUN)], [kb.back_button(None, BACK)],
    ])
    if callback.message:
        await safe_edit_text(callback.message, QUESTION, reply_markup=markup)


@router.callback_query(F.data == RUN)
@require_bot_owner_handler
async def run_sync(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    await callback.answer()
    try:
        note = f"✅ {html.escape(repair_summary(await repair_current_capacity_snapshots(session)))}"
    except SQLAlchemyError:
        logger.exception("representative capacity sync failed")
        await rollback_quiet(session)
        note = FAILED
    if callback.message:
        markup = InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(None, BACK)]])
        await safe_edit_text(callback.message, f"<b>{LABEL}</b>\n\n{note}", reply_markup=markup)
