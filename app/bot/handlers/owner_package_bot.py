"""Owner screens for moving a representative to another package: package, time, payment, confirmation."""

from __future__ import annotations

import html
import logging
import re

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.auth import is_platform_admin, require_bot_owner_handler, require_platform_rep_mgmt
from app.bot.keyboards import back_button
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, ResellerProfile
from app.services import bot_feedback_texts as feedback
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_toman
from app.services.owner_package_change import (
    NOT_FOUND,
    RIGHTS_NOTE,
    WAY_CLOSED,
    WAY_RENEW,
    OwnerChangeView,
    OwnerChoice,
    OwnerWay,
    owner_change_view,
)
from app.services.owner_package_invoice import PAY_FREE, PAY_INVOICE, PAY_WALLET, PAYMENTS, settle_change
from app.services.package_offers import WAY_DIFFERENCE, WAY_FRESH
from app.services.platform_identity import deliverable_telegram_id
from app.services.redact import user_safe_error

logger = logging.getLogger(__name__)
router = Router(name="owner_package_bot")

WAY_CODES = {"d": WAY_DIFFERENCE, "f": WAY_FRESH, "r": WAY_RENEW}
CODE_OF_WAY = {way: code for code, way in WAY_CODES.items()}
PAY_CODES = {"i": PAY_INVOICE, "w": PAY_WALLET, "z": PAY_FREE}
CODE_OF_PAY = {payment: code for code, payment in PAY_CODES.items()}
PAY_ICONS = {PAY_INVOICE: "🧾", PAY_WALLET: "👛", PAY_FREE: "🎁"}

LIST = re.compile(r"^rpc:l:(\d{1,9})\Z")
PACKAGE = re.compile(r"^rpc:p:(\d{1,9}):(\d{1,9})\Z")
WAY = re.compile(r"^rpc:w:(\d{1,9}):(\d{1,9}):([dfr])\Z")
# shop, package, generation, way, payment, amount: at most 47 bytes.
ASK = re.compile(r"^rpc:a:(\d{1,9}):(\d{1,9}):(\d{1,9}):([dfr]):([iwz]):(\d{1,10})\Z")
GO = re.compile(r"^rpc:g:(\d{1,9}):(\d{1,9}):(\d{1,9}):([dfr]):([iwz]):(\d{1,10})\Z")

FAILED = "تغییر بسته انجام نشد؛ اتصال پاسارگارد را بررسی و دوباره تلاش کنید"
Screen = tuple[str, InlineKeyboardMarkup]


def _button(text: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text[:64], callback_data=data)]


async def _shop(session: AsyncSession, shop_id: int) -> tuple[BotUser, ResellerProfile]:
    user = await session.get(BotUser, shop_id)
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == shop_id))
    if user is None or profile is None:
        raise ValueError("نماینده یافت نشد")
    return user, profile


def _money(amount: int) -> str:
    return format_toman(amount) if amount else "بدون هزینه"


def _open_choice(view: OwnerChangeView, plan_id: int) -> OwnerChoice:
    choice = view.choice(plan_id)
    if choice is None:
        raise ValueError(NOT_FOUND)
    if choice.blocked:
        raise ValueError(choice.blocked)
    return choice


def _way(choice: OwnerChoice, code: str) -> OwnerWay:
    way = next((one for one in choice.ways if one.way == WAY_CODES[code]), None)
    if way is None:
        raise ValueError(WAY_CLOSED)
    return way


def list_screen(user: BotUser, view: OwnerChangeView) -> Screen:
    shop_id = int(user.id)
    name = html.escape(user.full_name or user.username or f"#{shop_id}")
    current = html.escape(view.current.name) if view.current else "بدون بسته"
    lines = ["🔄 <b>تغییر بسته</b>", "", f"نماینده: {name}", f"بستهٔ فعلی: <b>{current}</b>"]
    rows = [
        _button(f"{one.plan.name} · {one.label}", f"rpc:p:{shop_id}:{int(one.plan.id)}")
        for one in view.choices if not one.blocked
    ]
    if closed := [one for one in view.choices if one.blocked]:
        lines += ["", "ممکن نیست:"]
        lines += [f"• {html.escape(one.plan.name)}: {html.escape(one.blocked or '')}" for one in closed]
    lines += ["", "بستهٔ جدید را انتخاب کنید:" if rows else "بستهٔ دیگری برای این نماینده ممکن نیست."]
    rows.append([back_button(None, f"adm:resellers:view:{shop_id}")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def ways_screen(shop_id: int, choice: OwnerChoice) -> Screen:
    plan_id = int(choice.plan.id)
    lines = [f"🔄 <b>{html.escape(choice.plan.name)}</b>"]
    rows = []
    for way in choice.ways:
        lines += ["", f"<b>{way.title}</b> · {_money(way.amount)}", way.explanation]
        rows.append(_button(f"{way.title} · {_money(way.amount)}", f"rpc:w:{shop_id}:{plan_id}:{CODE_OF_WAY[way.way]}"))
    if choice.changes_rights:
        lines += ["", f"⚠️ {RIGHTS_NOTE}"]
    rows.append([back_button(None, f"rpc:l:{shop_id}")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def payments_screen(user: BotUser, view: OwnerChangeView, choice: OwnerChoice, way: OwnerWay) -> Screen:
    shop_id, plan_id = int(user.id), int(choice.plan.id)
    has_invoice = way.may_be_invoiced and deliverable_telegram_id(user.telegram_id) is not None
    payments = [*([PAY_INVOICE] if has_invoice else []), *([PAY_WALLET] if way.amount else []), PAY_FREE]
    tail = f"{shop_id}:{plan_id}:{view.generation}:{CODE_OF_WAY[way.way]}"
    rows = [
        _button(f"{PAY_ICONS[one]} {PAYMENTS[one]}", f"rpc:a:{tail}:{CODE_OF_PAY[one]}:{way.amount}") for one in payments
    ]
    rows.append([back_button(None, f"rpc:p:{shop_id}:{plan_id}")])
    text = (
        f"💳 <b>پرداخت</b>\n\nبسته: {html.escape(choice.plan.name)}\n{way.title}: <b>{_money(way.amount)}</b>\n"
        f"کیف پول نماینده: {format_toman(int(user.wallet_balance or 0))}"
    )
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_screen(shop_id: int, choice: OwnerChoice, way: OwnerWay, tail: str, payment: str) -> Screen:
    what = {
        PAY_INVOICE: f"صورت‌حساب {_money(way.amount)} برای نماینده فرستاده شود؟ بسته بعد از پرداخت عوض می‌شود.",
        PAY_WALLET: f"{_money(way.amount)} از کیف پول نماینده کم و بسته همین حالا عوض شود؟",
        PAY_FREE: "بسته همین حالا و بدون دریافت پول عوض شود؟",
    }[payment]
    lines = [f"🔄 <b>{html.escape(choice.plan.name)}</b> · {way.title}", "", what]
    if choice.changes_rights:
        lines += ["", f"⚠️ {RIGHTS_NOTE}"]
    rows = [
        _button("✅ بله، انجام شود", f"rpc:g:{tail}"),
        [back_button(None, f"rpc:w:{shop_id}:{int(choice.plan.id)}:{CODE_OF_WAY[way.way]}")],
    ]
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def _show(callback: CallbackQuery, screen: Screen) -> None:
    await callback.answer()
    if callback.message is not None:
        await safe_edit_text(callback.message, screen[0], reply_markup=screen[1])


async def _screen(session: AsyncSession, data: str) -> Screen:
    """The read-only screen behind a button; raises ``ValueError`` (safe to show)."""
    kind = data.split(":")[1]
    if kind == "l":
        user, profile = await _shop(session, int(LIST.match(data).group(1)))
        return list_screen(user, await owner_change_view(session, profile))
    match = {"p": PACKAGE, "w": WAY, "a": ASK}[kind].match(data)
    user, profile = await _shop(session, int(match.group(1)))
    view = await owner_change_view(session, profile)
    choice = _open_choice(view, int(match.group(2)))
    if kind == "p":
        return ways_screen(int(user.id), choice)
    if kind == "w":
        return payments_screen(user, view, choice, _way(choice, match.group(3)))
    way = _way(choice, match.group(4))
    if view.generation != int(match.group(3)) or way.amount != int(match.group(6)):
        raise ValueError(WAY_CLOSED)
    return confirm_screen(int(user.id), choice, way, data.removeprefix("rpc:a:"), PAY_CODES[match.group(5)])


@router.callback_query(F.data.regexp("|".join(one.pattern for one in (LIST, PACKAGE, WAY, ASK))))
@require_bot_owner_handler
@require_platform_rep_mgmt
async def open_screen(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    if not is_platform_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    try:
        screen = await _screen(session, callback.data or "")
    except ValueError as exc:
        await callback.answer(user_safe_error(exc, limit=180), show_alert=True)
        return
    await _show(callback, screen)


@router.callback_query(F.data.regexp(GO.pattern))
@require_bot_owner_handler
@require_platform_rep_mgmt
async def apply_change(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    match = GO.match(callback.data or "")
    if not is_platform_admin(db_user) or match is None:
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    shop_id = int(match.group(1))
    try:
        user, profile = await _shop(session, shop_id)
        text = await settle_change(
            session, user=user, profile=profile, plan_id=int(match.group(2)), generation=int(match.group(3)),
            way=WAY_CODES[match.group(4)], payment=PAY_CODES[match.group(5)], agreed_amount=int(match.group(6)),
        )
    except ValueError as exc:
        await callback.answer(user_safe_error(exc, limit=180), show_alert=True)
        return
    except Exception:  # noqa: BLE001 - the detail stays in the log, the owner sees a safe text
        logger.exception("owner package change failed reseller=%s", shop_id)
        await rollback_quiet(session)
        await callback.answer(FAILED, show_alert=True)
        return
    await _show(callback, (
        f"✅ {html.escape(text)}",
        InlineKeyboardMarkup(inline_keyboard=[[back_button(None, f"adm:resellers:view:{shop_id}")]]),
    ))
