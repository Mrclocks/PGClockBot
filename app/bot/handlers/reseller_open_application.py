"""A customer whose application is still open: pay it, give it up, or see that it is reviewed.

The same screen serves an application to the platform and, in a shop's bot, a request to that shop; one made
somewhere else is only said to exist.
"""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.menu_nav import present_order_pay
from app.bot.nav_inline import present_inline_only
from app.bot.tg_utils import safe_edit_text
from app.config import get_settings
from app.db.models import BotUser
from app.services.checkout_cancel import cancel_customer_checkout
from app.services.date_display import format_date
from app.services.formatting import format_message, format_toman
from app.services.reseller_open_application import OpenApplication, open_application
from app.services.users import get_all_settings

router = Router(name="reseller_open_application")

PAY_CALLBACK = "resapply:pay"
CANCEL_PREFIX = "resapply:x:"
CONFIRM_PREFIX = "resapply:xy:"
HOME_CALLBACK = "resapply:home"
GONE = "این درخواست دیگر باز نیست"
CANCELLED = "درخواست لغو شد"
NO_PAYMENT_METHOD = "الان روش پرداختی فعال نیست؛ درخواستی ثبت نشد. با پشتیبانی تماس بگیرید."
PAYMENT_CLOSED = "الان روش پرداختی فعال نیست؛ کمی بعد دوباره تلاش کنید یا با پشتیبانی تماس بگیرید."
CONFIRM_TEXT = (
    "درخواست لغو می‌شود. اگر مبلغ را کارت‌به‌کارت واریز کرده‌اید ولی رسیدش را نفرستاده‌اید، "
    "لغو نکنید و رسید را بفرستید."
)


ELSEWHERE = "یک درخواست دیگر شما هنوز باز است؛ اول آن را در همان رباتی که ثبت کرده‌اید تمام یا لغو کنید."


def application_title(found: OpenApplication) -> str:
    if found.shop_id is None:
        return f"درخواست نمایندگی #{found.id}"
    return f"{'تمدید' if found.is_renewal else 'درخواست'} زیرمجموعگی #{found.id}"


def application_text(found: OpenApplication) -> str:
    lines = [f"پلن: <b>{html.escape(found.plan_name)}</b>", f"تاریخ: {format_date(found.created_at)}"]
    if found.amount:
        lines.insert(1, f"مبلغ: <b>{format_toman(found.amount, get_settings().currency)}</b>")
    if found.order_id is None:
        lines += ["", "⏳ در حال بررسی است. نتیجه همین‌جا برایتان فرستاده می‌شود."]
    elif found.may_cancel:
        lines += ["", "هنوز پرداخت نشده است."]
    else:
        lines += ["", "پرداخت آنلاین آن هنوز باز است؛ تا مشخص شدن نتیجه لغو نمی‌شود."]
    return format_message(application_title(found), "\n".join(lines))


def application_markup(found: OpenApplication, ui: dict[str, str]) -> InlineKeyboardMarkup:
    rows = []
    if found.order_id is not None:
        rows.append([InlineKeyboardButton(text="💳 پرداخت", callback_data=PAY_CALLBACK)])
    if found.may_cancel:
        rows.append([InlineKeyboardButton(text="❌ انصراف", callback_data=f"{CANCEL_PREFIX}{found.order_id}")])
    rows.append([kb.back_button(ui, "menu:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def show_open_application(
    message: Message | None, session: AsyncSession, db_user: BotUser, *, shop_id: int | None = None
) -> bool:
    """Show the open application instead of the plans; ``False`` when the customer has none."""
    found = await open_application(session, int(db_user.id))
    if found is None or message is None:
        return found is not None
    ui = await get_all_settings(session)
    if found.shop_id != shop_id:
        markup = InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(ui, "menu:home")]])
        await present_inline_only(message, text=ELSEWHERE, inline=markup)
        return True
    await present_inline_only(message, text=application_text(found), inline=application_markup(found, ui))
    return True


async def _own_here(session: AsyncSession, db_user: BotUser, shop_id: int | None) -> OpenApplication | None:
    """The open application when it was made in this bot."""
    found = await open_application(session, int(db_user.id))
    return found if found is not None and found.shop_id == shop_id else None


@router.callback_query(F.data == PAY_CALLBACK)
async def pay_open_application(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    found = await _own_here(session, db_user, reseller_owner_id if is_reseller_bot else None)
    if found is None or found.order_id is None:
        await callback.answer(GONE if found is None else "این درخواست در حال بررسی است", show_alert=True)
        return
    if not kb.any_checkout_method_enabled(await get_all_settings(session)):
        await callback.answer(PAYMENT_CLOSED, show_alert=True)
        return
    await callback.answer()
    if callback.message:
        await present_order_pay(
            callback.message, session, db_user, found.order_id, state=state, summary=application_text(found),
            is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
        )


def _order_id(data: str | None) -> int:
    return int(str(data).rsplit(":", 1)[-1])


@router.callback_query(F.data.regexp(rf"^{CANCEL_PREFIX}\d{{1,12}}$"))
async def ask_to_cancel(callback: CallbackQuery) -> None:
    await callback.answer()
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ بله، لغو شود", callback_data=f"{CONFIRM_PREFIX}{_order_id(callback.data)}")],
        [kb.back_button(None, HOME_CALLBACK)],
    ])
    if callback.message:
        await safe_edit_text(callback.message, CONFIRM_TEXT, reply_markup=markup)


@router.callback_query(F.data.regexp(rf"^{CONFIRM_PREFIX}\d{{1,12}}$"))
async def confirm_cancel(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    """Give up exactly the application the customer saw; anything else of theirs is not cancelled here."""
    order_id = _order_id(callback.data)
    shop_id = reseller_owner_id if is_reseller_bot else None
    found = await _own_here(session, db_user, shop_id)
    if found is None or found.order_id != order_id:
        await callback.answer(GONE, show_alert=True)
        return
    try:
        await cancel_customer_checkout(session, user_id=int(db_user.id), order_id=order_id, shop_id=shop_id)
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer(CANCELLED)
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🤝 درخواست تازه", callback_data=HOME_CALLBACK)],
        [kb.back_button(None, "menu:home")],
    ])
    if callback.message:
        await safe_edit_text(callback.message, f"✅ {CANCELLED}.", reply_markup=markup)
