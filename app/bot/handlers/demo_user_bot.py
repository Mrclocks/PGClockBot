"""Mark a customer as a demo user in the bots (web: the switch on the customer page).

Needs ``demo_users``; the shop comes from the bot the update arrived on and the service checks the customer
against it on every tap. The buttons carry the wanted state, so a repeated tap changes nothing.

Callback data: ``dmu:v:<user>`` the screen, ``dmu:s:<user>:<0|1>`` set the state.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.demo_user_entries import DEMO_ROOT
from app.bot.feature_staff import resolve_feature_staff
from app.bot.nav_inline import with_inline_back
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.demo_users import DEMO_USERS_PERMISSION, load_demo_candidate, set_demo_user
from app.services.formatting import format_message
from app.services.shop_scope import ShopScopeError, resolve_shop_scope_id
from app.services.user_errors import domain_error_text
from app.services.users import get_all_settings

router = Router(name="demo_user_bot")

EXPLANATION = "سفارش‌ها و پرداخت‌های کاربر دمو در آمار و گزارش‌ها شمرده نمی‌شوند. سابقهٔ او پاک نمی‌شود."


async def _show(callback: CallbackQuery, session: AsyncSession, staff: dict, user_id: int) -> None:
    is_demo = (await load_demo_candidate(session, staff, user_id)).is_demo
    status = "این کاربر اکنون <b>دمو</b> است." if is_demo else "این کاربر اکنون مشتری <b>عادی</b> است."
    label = "↩️ برگرداندن به مشتری عادی" if is_demo else "🧪 علامت‌گذاری به‌عنوان دمو"
    rows = [[InlineKeyboardButton(text=label, callback_data=f"{DEMO_ROOT}:s:{user_id}:{0 if is_demo else 1}")]]
    back = f"adm:users:view:{user_id}" if resolve_shop_scope_id(staff) is None else f"res:user:{user_id}"
    if callback.message:
        await safe_edit_text(
            callback.message, format_message("🧪 کاربر دمو", f"{status}\n{EXPLANATION}"),
            reply_markup=with_inline_back(InlineKeyboardMarkup(inline_keyboard=rows), await get_all_settings(session), back),
        )


@router.callback_query(F.data.regexp(rf"^{DEMO_ROOT}:(?:v:\d{{1,10}}|s:\d{{1,10}}:[01])$"))
async def demo_user_screen(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    staff = await resolve_feature_staff(
        session, db_user, DEMO_USERS_PERMISSION, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not staff:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    _root, action, raw_id, *wanted = callback.data.split(":")
    try:
        if action == "s":
            await set_demo_user(session, staff, int(raw_id), is_demo=wanted == ["1"])
        await _show(callback, session, staff, int(raw_id))
    except (PermissionError, ShopScopeError):
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    await callback.answer(feedback.SAVED if action == "s" else None)
