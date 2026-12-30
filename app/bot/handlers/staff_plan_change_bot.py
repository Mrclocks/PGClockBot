"""Staff screens for moving a customer's service to another plan: plan, way, payment, reason.

The same screens serve the platform owner (``spc:a:``) and a shop's staff (``spc:s:``); only who may open them and
where the way back leads differ.
"""

from __future__ import annotations

import html
import logging
import re
import secrets
from dataclasses import dataclass
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.auth import is_platform_admin
from app.bot.handlers.action_reason import ask_reason, take_reason
from app.bot.keyboards import back_button
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, UserService
from app.services import bot_feedback_texts as feedback
from app.services.bot_principal_identity import resolve_bot_principal_bridge, shop_bot_panel_staff
from app.services.bot_user_admin import CUSTOMER_SERVICES_PERMISSION, get_owned_service, platform_service_customer
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_toman
from app.services.no_other_plan import FIX_PERMISSIONS, FIX_PLANS, FIX_SETTING, NoOtherPlan
from app.services.numbers import to_fa_digits
from app.services.package_changes import WAY_RENEW
from app.services.plan_change_notes import WAY_DIFFERENCE, WAY_FRESH
from app.services.redact import user_safe_error
from app.services.reseller_access import load_reseller_actor
from app.services.resellers import has_bot_perm
from app.services.shop_membership import is_shop_customer
from app.services.staff_action_claims import UnknownOutcome
from app.services.staff_plan_change import (
    PAY_FREE,
    PAY_INVOICE,
    PAY_WALLET,
    PAYMENTS,
    WAY_CLOSED,
    PlanChoice,
    StaffChangeView,
    StaffPlan,
    StaffWay,
    change_customer_plan,
    staff_change_view,
)

logger = logging.getLogger(__name__)
router = Router(name="staff_plan_change_bot")

WAY_CODES = {"d": WAY_DIFFERENCE, "f": WAY_FRESH, "r": WAY_RENEW}
CODE_OF_WAY = {way: code for code, way in WAY_CODES.items()}
PAY_CODES = {"i": PAY_INVOICE, "w": PAY_WALLET, "z": PAY_FREE}
CODE_OF_PAY = {payment: code for code, payment in PAY_CODES.items()}
PAY_ICONS = {PAY_INVOICE: "🧾", PAY_WALLET: "👛", PAY_FREE: "🎁"}
IDS = r"(\d{1,10}):(\d{1,10})"
# office, screen, customer, service, plan, way, payment, amount: at most 55 bytes.
SCREEN = re.compile(rf"^spc:([as]):([lpwg]):{IDS}(?::(\d{{1,10}}))?(?::([dfr]))?(?::([iwz]):(\d{{1,10}}))?\Z")
BACK = {"a": "adm:users:svc:", "s": "res:svc:"}
FIX_SCREENS = {
    ("a", FIX_SETTING): "adm:st:sub:access:renewcat", ("s", FIX_SETTING): "res:st:sub:access:renewcat",
    ("a", FIX_PLANS): "adm:plans", ("s", FIX_PLANS): "res:plans",
}
KEY_SLOT = "spc_key"
FAILED = "تغییر پلن انجام نشد؛ اتصال پاسارگارد را بررسی و دوباره تلاش کنید"
Screen = tuple[str, InlineKeyboardMarkup]


@dataclass(frozen=True, slots=True)
class Desk:
    """Who is asking, for which service; every screen loads it anew."""

    office: str
    staff: dict[str, Any]
    shop_id: int | None
    customer: BotUser
    service: UserService
    # Which of ``FIX_PERMISSIONS`` this person holds in the bot.
    may_open: frozenset[str] = frozenset()

    @property
    def ids(self) -> str:
        return f"{int(self.customer.id)}:{int(self.service.id)}"

    def data(self, screen: str, *tail: object) -> str:
        return ":".join(["spc", self.office, screen, self.ids, *(str(one) for one in tail)])


async def _platform_desk(session: AsyncSession, db_user: BotUser, customer_id: int, service_id: int) -> Desk:
    if not is_platform_admin(db_user):
        raise PermissionError(feedback.NOT_ADMIN)
    resolution = await resolve_bot_principal_bridge(session, db_user=db_user, is_reseller_bot=False)
    if resolution is None:
        raise PermissionError(feedback.NOT_ADMIN)
    customer = await platform_service_customer(session, bot_user_id=customer_id, service_id=service_id)
    service = await get_owned_service(session, bot_user_id=customer_id, service_id=service_id, shop_id=None)
    return Desk("a", dict(resolution.staff), None, customer, service, frozenset(FIX_PERMISSIONS.values()))


async def _shop_desk(
    session: AsyncSession, db_user: BotUser, customer_id: int, service_id: int, *, is_reseller_bot: bool,
    reseller_owner_id: int | None,
) -> Desk:
    owner_id, profile = await load_reseller_actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or not profile or not has_bot_perm(profile, CUSTOMER_SERVICES_PERMISSION):
        raise PermissionError(feedback.NO_ACCESS)
    customer = await session.get(BotUser, customer_id)
    if customer is None or not await is_shop_customer(session, customer, int(owner_id)):
        raise PermissionError(feedback.NO_ACCESS)
    service = await get_owned_service(session, bot_user_id=customer_id, service_id=service_id, shop_id=int(owner_id))
    staff = await shop_bot_panel_staff(session, profile=profile, db_user=db_user)
    if staff is None:
        raise PermissionError(feedback.NO_ACCESS)
    may_open = frozenset(key for key in FIX_PERMISSIONS.values() if has_bot_perm(profile, key))
    return Desk("s", staff, int(owner_id), customer, service, may_open)


def _button(text: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text[:64], callback_data=data)]


def _money(amount: int) -> str:
    return format_toman(amount) if amount else "بدون هزینه"


def _fix_row(desk: Desk, nothing: NoOtherPlan) -> list[list[InlineKeyboardButton]]:
    if FIX_PERMISSIONS[nothing.fix] not in desk.may_open:
        return []
    icon = "⚙️" if nothing.fix == FIX_SETTING else "🛍"
    return [_button(f"{icon} {nothing.fix_label}", FIX_SCREENS[(desk.office, nothing.fix)])]


def list_screen(desk: Desk, view: StaffChangeView) -> Screen:
    lines = [
        "🔀 <b>تغییر پلن</b>", "", f"سرویس: {html.escape(desk.service.pg_username or f'#{desk.service.id}')}",
        f"پلن فعلی: <b>{html.escape(view.current.name) if view.current else 'بدون پلن'}</b>",
        "", f"{view.nothing.text}.\n{view.nothing.hint}" if view.nothing else "پلن جدید را انتخاب کنید:",
    ]
    rows = [
        _button(f"{one.plan.name} · {_money(min(way.amount for way in one.ways))}", desk.data("p", int(one.plan.id)))
        for one in view.plans
    ]
    if view.nothing:
        rows += _fix_row(desk, view.nothing)
    rows.append([back_button(None, f"{BACK[desk.office]}{desk.ids}")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def ways_screen(desk: Desk, one: StaffPlan) -> Screen:
    lines = [f"🔀 <b>{html.escape(one.plan.name)}</b>"]
    rows = []
    for way in one.ways:
        lines += ["", f"<b>{way.title}</b> · {_money(way.amount)}", html.escape(way.explanation)]
        lines += [html.escape(to_fa_digits(f"{label}: {value}")) for label, value in way.rows]
        lines += [f"⚠️ {html.escape(to_fa_digits(warning))}" for warning in way.warnings]
        rows.append(_button(
            f"{way.title} · {_money(way.amount)}", desk.data("w", int(one.plan.id), CODE_OF_WAY[way.way])
        ))
    rows.append([back_button(None, desk.data("l"))])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def payments_screen(desk: Desk, view: StaffChangeView, one: StaffPlan, way: StaffWay) -> Screen:
    plan_id = int(one.plan.id)
    text = (
        f"💳 <b>پرداخت</b>\n\nپلن: {html.escape(one.plan.name)}\n{way.title}: <b>{_money(way.amount)}</b>\n"
        f"کیف پول مشتری: {format_toman(view.wallet)}\n\nبعد از انتخاب، علت را می‌نویسید و تغییر انجام می‌شود."
    )
    rows = [
        _button(
            f"{PAY_ICONS[payment]} {PAYMENTS[payment]}",
            desk.data("g", plan_id, CODE_OF_WAY[way.way], CODE_OF_PAY[payment], way.amount),
        )
        for payment in way.payments
    ]
    rows.append([back_button(None, desk.data("p", plan_id))])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


async def _show(callback: CallbackQuery, screen: Screen) -> None:
    await callback.answer()
    if callback.message is not None:
        await safe_edit_text(callback.message, screen[0], reply_markup=screen[1])


async def _screen(session: AsyncSession, desk: Desk, match: re.Match[str]) -> Screen:
    """The read-only screen behind a button; raises ``ValueError`` (safe to show)."""
    view = await staff_change_view(
        session, desk.staff, customer=desk.customer, service=desk.service, shop_id=desk.shop_id
    )
    if match.group(2) == "l":
        return list_screen(desk, view)
    one = view.plan(int(match.group(5) or 0))
    if one is None:
        raise ValueError(WAY_CLOSED)
    if match.group(2) == "p":
        return ways_screen(desk, one)
    way = one.way(WAY_CODES.get(match.group(6) or "", ""))
    if way is None:
        raise ValueError(WAY_CLOSED)
    return payments_screen(desk, view, one, way)


async def _apply(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, desk: Desk, match: re.Match[str]
) -> Screen | None:
    """Ask for the reason first; the key made with that question lets one answer change the plan once."""
    if not (match.group(5) and match.group(6) and match.group(7)):
        raise ValueError(WAY_CLOSED)
    key = (await state.get_data()).get(KEY_SLOT)
    reason = await take_reason(state, callback)
    if reason is None or not key:
        await state.update_data(**{KEY_SLOT: secrets.token_hex(16)})
        await ask_reason(callback, state, label="علت تغییر پلن")
        return None
    choice = PlanChoice(
        int(match.group(5)), WAY_CODES[match.group(6)], PAY_CODES[match.group(7)], int(match.group(8)), str(key)
    )
    done_rows = [[back_button(None, f"{BACK[desk.office]}{desk.ids}")]]
    text = await change_customer_plan(
        session, desk.staff, customer=desk.customer, service=desk.service, shop_id=desk.shop_id, choice=choice,
        reason=reason,
    )
    return f"✅ {html.escape(text)}", InlineKeyboardMarkup(inline_keyboard=done_rows)


@router.callback_query(F.data.regexp(SCREEN.pattern))
async def open_or_apply(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    match = SCREEN.match(callback.data or "")
    if match is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    customer_id, service_id = int(match.group(3)), int(match.group(4))
    try:
        if match.group(1) == "a" and not is_reseller_bot:
            desk = await _platform_desk(session, db_user, customer_id, service_id)
        else:
            desk = await _shop_desk(
                session, db_user, customer_id, service_id, is_reseller_bot=is_reseller_bot,
                reseller_owner_id=reseller_owner_id,
            )
        if match.group(2) == "g":
            screen = await _apply(callback, session, state, desk, match)
        else:
            screen = await _screen(session, desk, match)
    except (ValueError, PermissionError, UnknownOutcome) as exc:
        await rollback_quiet(session)
        await callback.answer(user_safe_error(exc, limit=180), show_alert=True)
        return
    except Exception:  # noqa: BLE001 - the detail stays in the log, staff see a safe text
        logger.exception("staff plan change failed service=%s", service_id)
        await rollback_quiet(session)
        await callback.answer(FAILED, show_alert=True)
        return
    if screen is not None:
        await _show(callback, screen)
