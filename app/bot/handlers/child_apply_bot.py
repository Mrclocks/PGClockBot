"""Shop bot: a customer asks the representative for sub-representation, or renews the one they have.

Every ``resapply:`` tap in a shop's bot is answered here, before the platform's own application screens. What is
offered and whether it can still be given is decided by ``child_applications``; the shop is the bot's own.
"""

from __future__ import annotations

import html
from collections.abc import Sequence

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, TelegramObject
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.handlers.reseller_open_application import NO_PAYMENT_METHOD, show_open_application
from app.bot.handlers.terms import prompt_terms_if_needed
from app.bot.menu_nav import present_order_pay
from app.bot.nav_inline import present_inline_only
from app.bot.reply_keyboards import BTN_CHILD_APPLY, BTN_CHILD_OWN
from app.bot.reseller_apply_name_step import (
    AUTO_PREFIX,
    CONFIRM_PREFIX,
    ResellerApplyNameStates,
    ask_requested_username,
    chosen_username,
)
from app.config import get_settings
from app.db.models import BotUser, ChildPackage, Order, ResellerApplication
from app.services import bot_feedback_texts as feedback
from app.services import child_applications as applications
from app.services.button_styles import resolve_category_button_style
from app.services.catalog_descriptions import category_picker_body, category_plans_body, with_category_intro, with_descriptions
from app.services.child_offers import offered_now
from app.services.child_packages import PackageGroup, shop_package, shown_packages
from app.services.child_sales import open_shop, selling_shop
from app.services.date_display import format_date
from app.services.formatting import format_message, format_number, format_toman
from app.services.user_errors import domain_error_text
from app.services.users import get_all_settings

router = Router(name="child_apply_bot")

HOME, RENEW = "resapply:home", "resapply:renew"
CATEGORY, PACKAGE, BUY = "resapply:cat:", "resapply:plan:", "resapply:buy:"
TITLE, OWN_TITLE = BTN_CHILD_APPLY, BTN_CHILD_OWN
WHAT_IT_IS = "با هر پلن، ربات و پنل فروش خودتان را می‌گیرید."
ONLOOKER = "👁 این چیزی است که مشتری می‌بیند؛ با حساب شما خرید انجام نمی‌شود."
OTHERS = "سایر"
NAME_WORDS = {"title": "نام کاربری پنل فروش", "used_for": "پنل فروش شما"}
SHORTER = "⚠️ ممکن است این پلن زودتر از مدتش تمام شود؛ قبل از خرید از پشتیبانی بپرسید."
SENT = "درخواست #{number} برای تأیید فرستاده شد و نتیجه همین‌جا برایتان می‌آید."


async def in_shop_bot(_event: TelegramObject, is_reseller_bot: bool = False, reseller_owner_id: int | None = None) -> bool:
    return bool(is_reseller_bot and reseller_owner_id)


router.callback_query.filter(in_shop_bot)


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _price(price: int) -> str:
    return format_toman(price, get_settings().currency) if price else "رایگان"


def _markup(rows: list[list[InlineKeyboardButton]], ui: dict[str, str], back: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[*rows, [kb.back_button(ui, back)]])


def _number(callback: CallbackQuery, prefix: str) -> int:
    raw = str(callback.data).removeprefix(prefix)
    return int(raw) if raw.isdigit() and len(raw) < 10 else 0


def package_text(package: ChildPackage, *, is_shorter: bool) -> str:
    lines = [html.escape(package.description), ""] if package.description else []
    lines += [
        f"حجم: <b>{format_number(package.gb)} گیگ</b>",
        f"سقف کاربر: <b>{format_number(package.users) if package.users else 'نامحدود'}</b>",
    ]
    if package.duration_days:
        lines.append(f"مدت: <b>{format_number(package.duration_days)} روز</b>")
    lines.append(f"قیمت: <b>{_price(package.price)}</b>")
    if is_shorter:
        lines += ["", SHORTER]
    return format_message(html.escape(package.name), "\n".join(lines))


def member_text(member: applications.Membership) -> str:
    status = "غیرفعال" if not member.is_on else "زمان تمام شده" if member.has_ended else "فعال"
    lines = [f"وضعیت: <b>{status}</b>"]
    if member.package is not None:
        lines.append(f"پلن: <b>{html.escape(member.package.name)}</b>")
    if member.ends_at is not None:
        lines.append(f"پایان زمان: <b>{format_date(member.ends_at)}</b>")
    if member.package is not None:
        lines.append(f"قیمت تمدید: <b>{_price(member.package.price)}</b>")
    return format_message(OWN_TITLE, "\n".join(lines))


def _package_rows(group: PackageGroup, ui: dict[str, str]) -> list[list[InlineKeyboardButton]]:
    """The packages in their category's colour and icon, like the plans of the customers' shop."""
    icon = group.category.icon_custom_emoji_id if group.category is not None else None
    style = resolve_category_button_style(ui, group.category)
    return kb.plan_rows([
        kb._ikb(f"{p.name[:40]} — {_price(p.price)}", callback_data=f"{PACKAGE}{int(p.id)}", style=style, icon_custom_emoji_id=icon)
        for p in group.packages
    ], ui)


def _choices(groups: Sequence[PackageGroup], ui: dict[str, str]) -> tuple[str, list[list[InlineKeyboardButton]]]:
    """The categories when there are several, otherwise the packages themselves."""
    if len(groups) == 1:
        only = groups[0]
        body = with_descriptions(feedback.PICK_PLAN_BELOW, only.packages)
        return with_category_intro(only.category, body), _package_rows(only, ui)
    categories = [group.category for group in groups if group.category is not None]
    rows = kb.category_rows(ui, categories, prefix=CATEGORY, include_uncategorized=len(categories) < len(groups))
    return category_picker_body(categories), rows


async def _may_renew(session: AsyncSession, shop_id: int, member: applications.Membership) -> bool:
    return member.is_on and member.package is not None and await open_shop(session, shop_id) is not None


async def _offer(session: AsyncSession, db_user: BotUser, shop_id: int) -> list[PackageGroup]:
    """The packages this person is shown; ``ValueError`` says why there are none."""
    parent = await selling_shop(session, shop_id)
    if parent is None:
        raise ValueError(applications.SALES_CLOSED)
    if not applications.is_onlooker(db_user, shop_id):
        if refusal := await applications.refusal_for(session, db_user, shop_id):
            raise ValueError(refusal)
    groups = await offered_now(session, parent)
    if not groups:
        raise ValueError(applications.NO_ROOM_NOW)
    return groups


async def show_child_home(message: Message, session: AsyncSession, db_user: BotUser, shop_id: int) -> None:
    """What this person can do now: finish the open request, see and renew their own, or choose a package."""
    if await show_open_application(message, session, db_user, shop_id=shop_id):
        return
    ui = await get_all_settings(session)
    member = await applications.membership_of(session, int(db_user.id), shop_id)
    if member is not None:
        rows = [[_button("🔄 تمدید", RENEW)]] if await _may_renew(session, shop_id, member) else []
        await present_inline_only(message, text=member_text(member), inline=_markup(rows, ui, "menu:home"))
        return
    try:
        choices, rows = _choices(await _offer(session, db_user, shop_id), ui)
        text = f"{WHAT_IT_IS}\n\n{choices}"
    except ValueError as exc:
        await present_inline_only(message, text=format_message(TITLE, str(exc)), inline=_markup([], ui, "menu:home"))
        return
    if applications.is_onlooker(db_user, shop_id):
        text = f"{text}\n\n{ONLOOKER}"
    await present_inline_only(message, text=format_message(TITLE, text), inline=_markup(rows, ui, "menu:home"))


async def _show_category(
    message: Message, session: AsyncSession, db_user: BotUser, shop_id: int, category_id: int
) -> None:
    parent = await selling_shop(session, shop_id)
    if parent is None:
        raise ValueError(applications.SALES_CLOSED)
    groups = await offered_now(session, parent)
    if len(groups) == 1:
        # The first screen already is this list; show it, not a copy whose Back leads to it.
        await show_child_home(message, session, db_user, shop_id)
        return
    group = next((g for g in groups if (int(g.category.id) if g.category is not None else 0) == category_id), None)
    if group is None:
        raise ValueError(applications.UNAVAILABLE)
    ui = await get_all_settings(session)
    title = html.escape(group.category.name) if group.category is not None else OTHERS
    text = format_message(title, category_plans_body(group.category, group.packages, prompt=feedback.PICK_PLAN_BELOW))
    await present_inline_only(message, text=text, inline=_markup(_package_rows(group, ui), ui, HOME))


async def _offered(session: AsyncSession, shop_id: int, package_id: int) -> tuple[ChildPackage, bool]:
    """A package customers may choose now, and whether it outlasts the shop itself."""
    parent = await selling_shop(session, shop_id)
    package = await shop_package(session, shop_id, package_id)
    if parent is None:
        raise ValueError(applications.SALES_CLOSED)
    if package.id not in {shown.id for shown in await shown_packages(session, shop_id)}:
        raise ValueError(applications.UNAVAILABLE)
    return package, await applications.outlives_shop(session, parent, int(package.duration_days))


async def _show_package(message: Message, session: AsyncSession, shop_id: int, package_id: int) -> None:
    package, is_shorter = await _offered(session, shop_id, package_id)
    ui = await get_all_settings(session)
    rows = [[_button("✅ ثبت درخواست", f"{BUY}{int(package.id)}")]]
    await present_inline_only(message, text=package_text(package, is_shorter=is_shorter), inline=_markup(rows, ui, f"{CATEGORY}{package.category_id or 'none'}"))


async def _refused(callback: CallbackQuery, exc: ValueError) -> None:
    await callback.answer(domain_error_text(exc), show_alert=True)


@router.callback_query(F.data == HOME)
async def home(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, reseller_owner_id: int) -> None:
    await callback.answer()
    if callback.message:
        await show_child_home(callback.message, session, db_user, reseller_owner_id)


@router.callback_query(F.data.startswith(CATEGORY))
async def category(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, reseller_owner_id: int) -> None:
    try:
        if callback.message:
            await _show_category(callback.message, session, db_user, reseller_owner_id, _number(callback, CATEGORY))
    except ValueError as exc:
        await _refused(callback, exc)
        return
    await callback.answer()


@router.callback_query(F.data.startswith(PACKAGE))
async def package_card(callback: CallbackQuery, session: AsyncSession, state: FSMContext, reseller_owner_id: int) -> None:
    if await state.get_state() == ResellerApplyNameStates.name.state:
        # Back from the name question: the next text is not a name any more.
        await state.set_state(None)
    try:
        if callback.message:
            await _show_package(callback.message, session, reseller_owner_id, _number(callback, PACKAGE))
    except ValueError as exc:
        await _refused(callback, exc)
        return
    await callback.answer()


@router.callback_query(F.data.startswith(BUY))
async def child_buy(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, reseller_owner_id: int
) -> None:
    """The shop's terms, then the name question; the request itself is made after the name."""
    if refusal := await applications.refusal_for(session, db_user, reseller_owner_id):
        await callback.answer(refusal, show_alert=True)
        return
    if await show_open_application(callback.message, session, db_user, shop_id=reseller_owner_id):
        await callback.answer()
        return
    ui = await get_all_settings(session)
    if await prompt_terms_if_needed(
        callback, session, db_user, state, ui, "buy_reseller", reseller_owner_id=reseller_owner_id
    ):
        return
    try:
        package, _is_shorter = await _offered(session, reseller_owner_id, _number(callback, BUY))
    except ValueError as exc:
        await _refused(callback, exc)
        return
    if package.price and not kb.any_checkout_method_enabled(ui):
        await callback.answer(NO_PAYMENT_METHOD, show_alert=True)
        return
    await callback.answer()
    if callback.message:
        await ask_requested_username(callback.message, state, session, plan_id=int(package.id), ui=ui, **NAME_WORDS)


async def _show_result(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, shop_id: int,
    app: ResellerApplication, order: Order | None,
) -> None:
    if callback.message is None:
        return
    if order is None:
        ui = await get_all_settings(session)
        text = format_message("✅ درخواست ثبت شد", SENT.format(number=int(app.id)))
        await present_inline_only(callback.message, text=text, inline=kb.back_home(ui))
        return
    summary = format_message(
        f"🧾 درخواست پنل فروش #{app.id}",
        f"پلن: {html.escape(app.agreed_name or '')}\nمبلغ: <b>{_price(int(order.amount))}</b>",
    )
    await present_order_pay(
        callback.message, session, db_user, int(order.id), state=state, summary=summary,
        is_reseller_bot=True, reseller_owner_id=shop_id,
    )


@router.callback_query(F.data.startswith(CONFIRM_PREFIX) | F.data.startswith(AUTO_PREFIX))
async def name_chosen(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, reseller_owner_id: int
) -> None:
    chosen = await chosen_username(callback, state)
    if chosen is None:
        return
    package_id, name = chosen
    try:
        app, order = await applications.open_request(session, db_user, reseller_owner_id, package_id, username=name)
    except ValueError as exc:
        await _refused(callback, exc)
        return
    await callback.answer()
    await _show_result(callback, session, db_user, state, reseller_owner_id, app, order)
    if await state.get_state() == ResellerApplyNameStates.name.state:
        await state.set_state(None)


@router.callback_query(F.data == RENEW)
async def renew(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, reseller_owner_id: int
) -> None:
    member = await applications.membership_of(session, int(db_user.id), reseller_owner_id)
    has_price = member is not None and member.package is not None and member.package.price
    if has_price and not kb.any_checkout_method_enabled(await get_all_settings(session)):
        await callback.answer(NO_PAYMENT_METHOD, show_alert=True)
        return
    try:
        app, order = await applications.open_renewal(session, db_user, reseller_owner_id)
    except ValueError as exc:
        await _refused(callback, exc)
        return
    await callback.answer()
    await _show_result(callback, session, db_user, state, reseller_owner_id, app, order)
