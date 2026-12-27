"""«گزارش مصرف» in the bots: a representative's own report, and the owner's from the representative's card."""

from __future__ import annotations

import html
import re

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.auth import is_platform_admin, require_bot_owner_handler, require_platform_rep_mgmt
from app.bot.keyboards import back_button
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, ResellerProfile
from app.services import bot_feedback_texts as feedback
from app.services.billing import is_payg
from app.services.formatting import format_bytes, format_toman
from app.services.pasarguard import get_pg
from app.services.payg_usage_report import NOT_PAYG, RANGE_NAMES, UsageReport, usage_report
from app.services.reseller_access import load_reseller_actor

router = Router(name="payg_usage_bot")
owner_router = Router(name="payg_usage_owner_bot")

USAGE_OF = re.compile(r"^adm:resellers:usage:(\d{1,9})\Z")
USERS_SHOWN = 5


def _cost(report: UsageReport, amount: int, traffic: int) -> str:
    return f"{format_toman(amount)} · {format_bytes(traffic)}" if report.bills_usage else format_toman(amount)


def report_text(report: UsageReport) -> str:
    lines = ["📊 <b>گزارش مصرف</b>", "", f"💰 موجودی: <b>{format_toman(report.balance)}</b>"]
    if report.time_left is not None:
        lines.append(f"⏳ با مصرف فعلی می‌ماند: {report.time_left}")
    lines.append("")
    lines += [f"{name}: {_cost(report, report.totals[key].amount, report.totals[key].traffic)}" for key, name in RANGE_NAMES.items()]
    if report.hours:
        lines += ["", "<b>ساعت به ساعت</b>"]
        lines += [f"{one.label} — {_cost(report, one.amount, one.traffic)}" for one in report.hours]
    if report.top_users is None:
        lines += ["", "کاربران پرمصرف: پاسارگارد جواب نداد"]
    elif report.top_users:
        lines += ["", "<b>کاربران پرمصرف</b> (دورهٔ فعلی)"]
        lines += [f"<code>{html.escape(one.username)}</code> — {format_bytes(one.used)}" for one in report.top_users[:USERS_SHOWN]]
    return "\n".join(lines)


async def _show(callback: CallbackQuery, session: AsyncSession, profile: ResellerProfile | None, *, back: str) -> None:
    if profile is None or not is_payg(profile):
        await callback.answer(NOT_PAYG, show_alert=True)
        return
    await callback.answer()
    report = await usage_report(session, profile, get_pg())
    if callback.message is not None:
        markup = InlineKeyboardMarkup(inline_keyboard=[[back_button(None, back)]])
        await safe_edit_text(callback.message, report_text(report), reply_markup=markup)


@router.callback_query(F.data == "res:usage")
async def my_usage(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    owner_id, profile = await load_reseller_actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or profile is None:
        await callback.answer(feedback.RESELLERS_ONLY, show_alert=True)
        return
    await _show(callback, session, profile, back="res:billing")


@owner_router.callback_query(F.data.regexp(USAGE_OF.pattern))
@require_bot_owner_handler
@require_platform_rep_mgmt
async def usage_of(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    match = USAGE_OF.match(callback.data or "")
    if not is_platform_admin(db_user) or match is None:
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    shop_id = int(match.group(1))
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == shop_id))
    await _show(callback, session, profile, back=f"adm:resellers:view:{shop_id}")
