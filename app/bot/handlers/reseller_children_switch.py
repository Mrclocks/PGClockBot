"""The owner's one-tap switch on a representative's card: may it create sub-representatives."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.auth import require_bot_owner_handler, require_platform_rep_mgmt
from app.bot.handlers.admin import _render_reseller_card
from app.db.models import BotUser, Role
from app.services.redact import user_safe_error
from app.services.representative_rights import children_switch_state, set_may_create_children
from app.services.reseller_wallet import load_reseller_profile

router = Router(name="reseller-children-switch")


@router.callback_query(F.data.regexp(r"^adm:resellers:kids:\d{1,18}$"))
@require_bot_owner_handler
@require_platform_rep_mgmt
async def toggle_children_switch(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    user = await session.get(BotUser, int((callback.data or "").rsplit(":", 1)[-1]))
    profile = await load_reseller_profile(session, int(user.id)) if user and user.role == Role.RESELLER.value else None
    current = await children_switch_state(session, profile)
    if user is None or profile is None or current is None:
        await callback.answer("این نماینده نمی‌تواند زیرمجموعه داشته باشد", show_alert=True)
        return
    try:
        # The decorator already admitted only the owner.
        allow = await set_may_create_children(session, int(profile.id), allow=not current, actor_is_owner=True)
    except ValueError as exc:
        await callback.answer(user_safe_error(exc, limit=160), show_alert=True)
        return
    await callback.answer("اجازهٔ ساخت زیرنماینده روشن شد" if allow else "اجازهٔ ساخت زیرنماینده خاموش شد")
    if callback.message:
        await _render_reseller_card(callback.message, session, user, edit=True)
