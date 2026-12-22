"""«🔄 خواندن از پاسارگارد» on a reseller's capacity screen (web: the same button on the reseller page).

Only the platform owner, who alone may do it on the web. The panel is only read; the recorded base capacity of a
«ظرفیت فعلی» reseller follows it.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.auth import require_bot_owner
from app.bot.keyboards import CAPACITY_SYNC_PREFIX
from app.db.models import BotUser
from app.services.numbers import to_fa_digits
from app.services.reseller_capacity_view import sync_reseller_capacity
from app.services.resellers import get_reseller_profile
from app.services.user_errors import domain_error_text

router = Router(name="reseller_capacity_sync_bot")


@router.callback_query(F.data.regexp(rf"^{CAPACITY_SYNC_PREFIX}\d{{1,10}}$"))
async def sync_capacity(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, is_reseller_bot: bool = False,
) -> None:
    if not await require_bot_owner(session, db_user, is_reseller_bot=is_reseller_bot, callback=callback):
        return
    profile = await get_reseller_profile(session, int(callback.data.removeprefix(CAPACITY_SYNC_PREFIX)))
    if profile is None:
        await callback.answer("نماینده یافت نشد", show_alert=True)
        return
    try:
        gb, users = await sync_reseller_capacity(session, profile)
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    gb_text = f"{to_fa_digits(gb)} گیگ" if gb else "حجم نامحدود"
    users_text = f"{to_fa_digits(users)} کاربر" if users else "کاربر نامحدود"
    await callback.answer(f"ظرفیت از پاسارگارد خوانده شد: {gb_text} · {users_text}", show_alert=True)
