"""Second and third steps of «ساخت نماینده» in the bot: the reseller package, then the shop username.

A package carries the PasarGuard role, limits, billing mode and permissions. Without
one, a panel with several roles cannot tell which role the new admin should get.
"""

from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.services.users import get_all_settings
from app.bot.auth import is_platform_admin, require_bot_owner_handler, require_platform_rep_mgmt
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, ResellerPlan
from app.services import bot_feedback_texts as feedback
from app.services.chat_records import keep_sent
from app.services.new_shop_children import package_fits_children, package_lets_children
from app.services.redact import user_safe_error
from app.services.resellers import (
    format_credentials_message,
    get_reseller_panel_base_url,
    grantable_reseller_plan,
    list_active_reseller_plans,
    provision_reseller,
)
from app.services.reseller_plan_payg import is_payg_plan
from app.services.shop_payg_prices import first_prices
from app.services.shop_usernames import ShopUsernameAffixes, load_shop_username_affixes, naming_hint

logger = logging.getLogger(__name__)
router = Router(name="make_reseller_plan")

CALLBACK_PREFIX = "mkres:p:"
NO_PLAN = 0
BASIC_PERMS = "dashboard,orders,tickets,stats"
APPROVER_PERMS = "dashboard,orders,payments,tickets,stats"
PLAN_BUTTON_LIMIT = 40
AUTO_NAME_CALLBACK = "mkres:auto"
CHILDREN_CALLBACK = "mkres:kids"
# The own prices of the new representative (``first_prices_bot``), kept here until it is made.
PRICES_CALLBACK = "mkres:rate"
PRICES_KEY = "first_prices"


class MakeResellerPlan(StatesGroup):
    choosing = State()
    naming = State()


def _plan_keyboard(plans: list, ui: dict[str, str]) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(
            text=f"{'[مصرفی]' if (p.billing_mode or 'fixed') == 'payg' else '[ثابت]'} {p.name}"[:64],
            callback_data=f"{CALLBACK_PREFIX}{int(p.id)}",
        )]
        for p in plans[:PLAN_BUTTON_LIMIT]
    ]
    rows.append([InlineKeyboardButton(text="بدون پلن", callback_data=f"{CALLBACK_PREFIX}{NO_PLAN}")])
    rows.append([kb.back_button(ui, "adm:resellers")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def ask_reseller_plan(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    *,
    user_id: int,
    can_approve: bool,
) -> None:
    """Remember the chosen customer and ask which package the new shop gets."""
    await state.set_state(MakeResellerPlan.choosing)
    await state.update_data(mkres_user_id=int(user_id), mkres_approve=bool(can_approve))
    plans = await list_active_reseller_plans(session)
    await message.answer(
        "پلن نمایندگی را انتخاب کنید.\n"
        "نقش پاسارگارد، سقف‌ها و دسترسی‌ها از همین پلن گرفته می‌شود. "
        "اگر پنل چند نقش دارد، انتخاب پلن لازم است.",
        reply_markup=_plan_keyboard(plans, await get_all_settings(session)),
    )


def _parse_plan_id(data: str) -> int | None:
    raw = data.removeprefix(CALLBACK_PREFIX)
    return int(raw) if raw.isdigit() else None


@router.callback_query(MakeResellerPlan.choosing, F.data.startswith(CALLBACK_PREFIX))
@require_bot_owner_handler
@require_platform_rep_mgmt
async def make_reseller_with_plan(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser
) -> None:
    if not is_platform_admin(db_user):
        await state.clear()
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    plan_id = _parse_plan_id(callback.data or "")
    data = await state.get_data()
    user = await session.get(BotUser, int(data.get("mkres_user_id") or 0))
    if plan_id is None or user is None:
        await state.clear()
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    try:
        plan = await grantable_reseller_plan(session, plan_id) if plan_id != NO_PLAN else None
        affixes = await load_shop_username_affixes(session)
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    children = package_lets_children(plan) if package_fits_children(plan) else None
    await state.update_data(mkres_plan_id=plan_id, mkres_children=children, **{PRICES_KEY: {}})
    await state.set_state(MakeResellerPlan.naming)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            _naming_text(affixes),
            parse_mode="HTML",
            reply_markup=_naming_keyboard(await get_all_settings(session), children, _may_set_prices(plan)),
        )


def _may_set_prices(plan: ResellerPlan | None) -> bool:
    return plan is not None and is_payg_plan(plan)


async def show_naming(message: Message, state: FSMContext, session: AsyncSession) -> None:
    """Back to the username step from a step beside it, with what was chosen so far."""
    data = await state.get_data()
    plan = await session.get(ResellerPlan, int(data.get("mkres_plan_id") or 0))
    await state.set_state(MakeResellerPlan.naming)
    await safe_edit_text(
        message,
        _naming_text(await load_shop_username_affixes(session)),
        reply_markup=_naming_keyboard(
            await get_all_settings(session), data.get("mkres_children"), _may_set_prices(plan)
        ),
        parse_mode="HTML",
    )


def _naming_text(affixes: ShopUsernameAffixes) -> str:
    return (
        "نام کاربری نماینده را بفرستید (همان یوزر وب‌پنل و ادمین پاسارگارد).\n"
        f"<i>{html.escape(naming_hint(affixes))}</i>"
    )


def _naming_keyboard(ui: dict[str, str], children: bool | None, prices: bool = False) -> InlineKeyboardMarkup:
    """``children``: may the new shop create sub-representatives; None hides the switch where it has no effect.

    ``prices``: the package bills usage, so the new shop may start with its own prices.
    """
    rows = [[InlineKeyboardButton(text="🎲 نام خودکار", callback_data=AUTO_NAME_CALLBACK)]]
    if children is not None:
        rows.append([InlineKeyboardButton(
            text=f"👥 ساخت زیرنماینده: {'روشن' if children else 'خاموش'}", callback_data=CHILDREN_CALLBACK,
        )])
    if prices:
        rows.append([InlineKeyboardButton(text="💱 نرخ اختصاصی", callback_data=PRICES_CALLBACK)])
    rows.append([kb.back_button(ui, "adm:resellers")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(MakeResellerPlan.naming, F.data == CHILDREN_CALLBACK)
@require_bot_owner_handler
@require_platform_rep_mgmt
async def toggle_new_shop_children(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser
) -> None:
    current = (await state.get_data()).get("mkres_children")
    if current is None:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await state.update_data(mkres_children=not current)
    await callback.answer("نمایندهٔ جدید می‌تواند زیرنماینده بسازد" if not current else "نمایندهٔ جدید زیرنماینده نمی‌سازد")
    if callback.message:
        await show_naming(callback.message, state, session)


@router.callback_query(MakeResellerPlan.naming, F.data == AUTO_NAME_CALLBACK)
@require_bot_owner_handler
@require_platform_rep_mgmt
async def make_reseller_auto_name(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser
) -> None:
    await callback.answer()
    if callback.message:
        await _create_shop(callback.message, state, session, db_user, shop_username=None)


@router.message(MakeResellerPlan.naming, F.text)
@require_bot_owner_handler
@require_platform_rep_mgmt
async def make_reseller_named(
    message: Message, state: FSMContext, session: AsyncSession, db_user: BotUser
) -> None:
    if kb.is_cancel_text(message.text):
        await state.clear()
        await message.answer(feedback.CANCELLED)
        return
    await _create_shop(message, state, session, db_user, shop_username=message.text)


async def _create_shop(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    *,
    shop_username: str | None,
) -> None:
    """Provision the shop; any refusal keeps the naming step so the admin can retry."""
    if not is_platform_admin(db_user):
        await state.clear()
        await message.answer(feedback.NOT_ADMIN)
        return
    data = await state.get_data()
    user = await session.get(BotUser, int(data.get("mkres_user_id") or 0))
    plan_id = data.get("mkres_plan_id")
    if user is None or plan_id is None:
        await state.clear()
        await message.answer(feedback.NOT_FOUND)
        return
    can_approve = bool(data.get("mkres_approve"))
    perms = APPROVER_PERMS if can_approve else BASIC_PERMS
    try:
        plan = await grantable_reseller_plan(session, int(plan_id)) if int(plan_id) != NO_PLAN else None
        creds = await provision_reseller(
            session,
            user=user,
            plan=plan,
            can_approve_receipts=can_approve,
            web_permissions=None if plan is not None else perms,
            bot_permissions=None if plan is not None else perms,
            panel_base_url=await get_reseller_panel_base_url(session),
            shop_username=shop_username,
            may_create_children=data.get("mkres_children"),
            first_prices=first_prices(plan, data.get(PRICES_KEY) or {}, actor=f"tg:{db_user.telegram_id}"),
        )
    except Exception as exc:
        logger.warning("make reseller from bot failed user_id=%s", user.id, exc_info=True)
        # A message, not an alert: the role hint is longer than an alert allows.
        await message.answer(
            f"خطا: {html.escape(user_safe_error(exc))}\n"
            "نام دیگری بفرستید یا «🎲 نام خودکار» را بزنید.",
            parse_mode="HTML",
        )
        return
    await state.clear()
    try:
        with keep_sent():  # a notice or review item, never a temporary panel
            await message.bot.send_message(
                user.telegram_id, format_credentials_message(creds), parse_mode="HTML"
            )
    except Exception:
        logger.debug("make reseller: credentials message not delivered", exc_info=True)
    await message.answer(
        f"کاربر {int(user.telegram_id)} نماینده شد ✅ — اطلاعات ورود ارسال شد"
    )
