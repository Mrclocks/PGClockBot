"""«گزارش مصرف» in the bots: a representative's own report, and the owner's from the representative's card."""

from __future__ import annotations

import html
import re

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.auth import is_platform_admin, require_bot_owner_handler, require_platform_rep_mgmt
from app.bot.keyboards import back_button, is_cancel_text
from app.bot.nav_input import ask_text, finish_text_step, try_legacy_cancel
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, ResellerProfile
from app.services import bot_feedback_texts as feedback
from app.services.billing import is_payg
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_bytes, format_toman
from app.services.numbers import to_fa_digits
from app.services.pasarguard import get_pg
from app.services.payg_forgive import CHANGED, NOTHING_OWED, forgive_usage, unbilled_usage
from app.services.payg_usage_cap import CAP_OFF, SUGGESTED_GB, CapView, cap_view, clear_cap, set_cap
from app.services.payg_usage_report import NOT_PAYG, RANGE_NAMES, UsageReport, usage_report
from app.services.redact import user_safe_error
from app.services.reseller_access import load_reseller_actor

router = Router(name="payg_usage_bot")
owner_router = Router(name="payg_usage_owner_bot")

USAGE_OF = re.compile(r"^adm:resellers:usage:(\d{1,9})\Z")
# ``a`` asks, ``y`` forgives: the shop and the two counter values the owner saw.
FORGIVE = re.compile(r"^prf:([ay]):(\d{1,9}):(\d{1,19}):(\d{1,19})\Z")
CARD = "adm:resellers:view:"
CAP_SET = re.compile(r"^res:cap:(\d{1,7})\Z")
CAP_OFF_OF = re.compile(r"^adm:resellers:capoff:(\d{1,9})\Z")
USERS_SHOWN = 5


class CapStates(StatesGroup):
    waiting_gb = State()


def _cost(report: UsageReport, amount: int, traffic: int) -> str:
    return f"{format_toman(amount)} · {format_bytes(traffic)}" if report.bills_usage else format_toman(amount)


def report_text(report: UsageReport) -> str:
    lines = ["📊 <b>گزارش مصرف</b>", "", f"💰 موجودی: <b>{format_toman(report.balance)}</b>"]
    if report.time_left is not None:
        lines.append(f"⏳ با مصرف فعلی می‌ماند: {report.time_left}")
    if report.unbilled is not None:
        lines.append(f"🧾 مصرف کسرنشده: {report.unbilled.text}")
    if report.cap is not None:
        lines.append(f"🚦 سقف مصرف: {report.cap.text}")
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


def _button(text: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text, callback_data=data)]


async def _show(
    callback: CallbackQuery, session: AsyncSession, profile: ResellerProfile | None, *, back: str, is_own: bool = False
) -> None:
    if profile is None or not is_payg(profile):
        await callback.answer(NOT_PAYG, show_alert=True)
        return
    await callback.answer()
    report = await usage_report(session, profile, get_pg())
    if callback.message is not None:
        rows = [[back_button(None, back)]]
        if report.cap is not None and is_own:
            rows.insert(0, _button("🚦 سقف مصرف", "res:cap"))
        elif report.cap is not None and report.cap.gb:
            rows.insert(0, _button("🚦 برداشتن سقف مصرف", f"adm:resellers:capoff:{int(profile.user_id)}"))
        if report.unbilled is not None and not is_own and back.startswith(CARD):
            data = f"prf:a:{int(profile.user_id)}:{report.unbilled.start}:{report.unbilled.end}"
            rows.insert(0, _button("🎁 بخشیدن مصرف کسرنشده", data))
        markup = InlineKeyboardMarkup(inline_keyboard=rows)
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
    await _show(callback, session, profile, back="res:billing", is_own=owner_id == db_user.id)


async def _own_profile(session: AsyncSession, db_user: BotUser) -> ResellerProfile | None:
    """The person's own shop: only the representative decides its cap, not the shop's other bot admins."""
    return await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == int(db_user.id)))


def cap_screen(cap: CapView, *, saved: bool = False) -> tuple[str, InlineKeyboardMarkup]:
    lines = ["✅ ذخیره شد.\n"] if saved else []
    lines += [
        "🚦 <b>سقف مصرف</b>", "", f"سقف فعلی: <b>{cap.text}</b>", "",
        "با پر شدن سقف، سرویس‌های شما قطع می‌شوند؛ در ۸۰٪ خبر می‌دهیم.",
        "سقف تازه از همین حالا و از صفر شمرده می‌شود.",
    ]
    choices = [InlineKeyboardButton(text=f"{to_fa_digits(gb)} گیگ", callback_data=f"res:cap:{gb}") for gb in SUGGESTED_GB]
    rows = [choices[:2], choices[2:], _button("✍️ مقدار دیگر", "res:cap:ask")]
    if cap.gb:
        rows.append(_button("🗑 برداشتن سقف", "res:cap:0"))
    rows.append([back_button(None, "res:usage")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "res:cap")
async def open_cap(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser) -> None:
    profile = await _own_profile(session, db_user)
    cap = await cap_view(session, profile) if profile is not None else None
    if cap is None:
        await callback.answer(CAP_OFF, show_alert=True)
        return
    await state.set_state(None)
    await callback.answer()
    if callback.message is not None:
        text, markup = cap_screen(cap)
        await safe_edit_text(callback.message, text, reply_markup=markup)


@router.callback_query(F.data.regexp(CAP_SET.pattern))
async def choose_cap(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    match, profile = CAP_SET.match(callback.data or ""), await _own_profile(session, db_user)
    if match is None or profile is None:
        await callback.answer(feedback.RESELLERS_ONLY, show_alert=True)
        return
    gb = int(match.group(1))
    try:
        if gb:
            await set_cap(session, profile, gb)
        else:
            await clear_cap(session, profile)
    except ValueError as exc:
        await rollback_quiet(session)
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await callback.answer("سقف مصرف ذخیره شد" if gb else "سقف مصرف برداشته شد")
    cap = await cap_view(session, profile)
    if callback.message is not None and cap is not None:
        text, markup = cap_screen(cap)
        await safe_edit_text(callback.message, text, reply_markup=markup)


@router.callback_query(F.data == "res:cap:ask")
async def ask_cap(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser) -> None:
    profile = await _own_profile(session, db_user)
    if profile is None or await cap_view(session, profile) is None:
        await callback.answer(CAP_OFF, show_alert=True)
        return
    await callback.answer()
    await ask_text(
        callback, state, prompt="🚦 سقف مصرف را به گیگ بفرستید، مثلاً ۲۵۰.", cancel_code="rs_set", return_to="res:cap",
        fsm_state=CapStates.waiting_gb, edit=True,
    )


@router.message(CapStates.waiting_gb)
async def save_cap(message: Message, state: FSMContext, session: AsyncSession, db_user: BotUser) -> None:
    if is_cancel_text(message.text):
        if not await try_legacy_cancel(message, state, session, db_user):
            await state.clear()
            await message.answer(feedback.CANCELLED)
        return
    profile = await _own_profile(session, db_user)
    if profile is None:
        await state.clear()
        return
    try:
        await set_cap(session, profile, message.text)
    except ValueError as exc:
        await rollback_quiet(session)
        await message.answer(f"⚠️ {html.escape(user_safe_error(exc))}")
        return
    text, markup = cap_screen(CapView(profile.usage_cap_gb, 0, False), saved=True)
    await finish_text_step(message, state, text=text, inline=markup)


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
    await _show(callback, session, profile, back=f"{CARD}{shop_id}")


@owner_router.callback_query(F.data.regexp(CAP_OFF_OF.pattern))
@require_bot_owner_handler
@require_platform_rep_mgmt
async def remove_cap_of(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    match = CAP_OFF_OF.match(callback.data or "")
    if not is_platform_admin(db_user) or match is None:
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    shop_id = int(match.group(1))
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == shop_id))
    if profile is not None and is_payg(profile):
        await clear_cap(session, profile, by_owner=True)
    await _show(callback, session, profile, back=f"{CARD}{shop_id}")


@owner_router.callback_query(F.data.regexp(FORGIVE.pattern))
@require_bot_owner_handler
@require_platform_rep_mgmt
async def forgive_step(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    """Ask with the amount, then forgive exactly that; a billing run in between makes the owner look again."""
    match = FORGIVE.match(callback.data or "")
    if not is_platform_admin(db_user) or match is None:
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    step, shop_id, start, end = match.group(1), *(int(part) for part in match.groups()[1:])
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == shop_id))
    try:
        if profile is None:
            raise ValueError(NOTHING_OWED)
        if step == "y":
            await forgive_usage(session, profile, get_pg(), start=start, end=end, actor=f"tg:{db_user.telegram_id}")
            await _show(callback, session, profile, back=f"{CARD}{shop_id}")
            return
        owed = await unbilled_usage(session, profile, end)
        if owed is None or owed.start != start:
            raise ValueError(CHANGED)
    except ValueError as exc:
        await rollback_quiet(session)
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await callback.answer()
    if callback.message is not None:
        rows = [_button("🎁 بله، ببخش", f"prf:y:{shop_id}:{start}:{end}"), [back_button(None, f"adm:resellers:usage:{shop_id}")]]
        text = f"🎁 <b>بخشیدن مصرف کسرنشده</b>\n\n{owed.text} بخشیده شود؟\nاین کار برگشت ندارد."
        await safe_edit_text(callback.message, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
