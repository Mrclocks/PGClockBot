"""Owner bot: a representative's two PasarGuard switches, as on its edit page in the web panel.

Callbacks name the wanted state instead of «flip», so a repeated tap changes nothing.
"""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.auth import require_bot_owner_handler, require_platform_rep_mgmt
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, ResellerProfile, Role
from app.services.pg_panel_access import RotationOutcome, finish_pg_password_rotation
from app.services.reseller_wallet import load_reseller_profile
from app.services.shop_panel_switches import Switch, current_access, set_panel_switch
from app.services.user_errors import domain_error_text

router = Router(name="reseller-panel-access")

PREFIX = "adm:resellers:pga"
NOT_FOUND = "این نماینده ادمین پاسارگارد ندارد"
LOGIN_OPENED = "✅ ورود باز شد. حالا یک رمز تازه تعیین شود: خود نماینده در «حساب و امنیت» وب‌پنل، یا شما در صفحهٔ ویرایش او."
ROTATED = "✅ رمز ادمین پاسارگارد عوض شد."
STILL_PENDING = "⚠️ پاسارگارد هنوز تغییر رمز را تأیید نکرده است؛ خودکار هم تکرار می‌شود."
LABELS: dict[Switch, str] = {"pages": "صفحه‌های پاسارگارد در پنل و ربات", "login": "ورود به خود پاسارگارد"}
CLOSE_QUESTIONS: dict[Switch, str] = {
    "pages": "صفحه‌های پاسارگارد از وب‌پنل و ربات این نماینده پنهان شود؟ اشتراک‌های مشتریانش را همچنان در «مشتری‌ها»ی وب‌پنل "
             "مدیریت می‌کند. ورود به خود پاسارگارد هم برای او و "
             "زیرمجموعه‌هایش بسته می‌شود. سرویس مشتریان تغییر نمی‌کند.",
    "login": "ورود این نماینده و زیرمجموعه‌هایش به خود پاسارگارد بسته شود؟ رمز فعلی‌شان با یک رمز پنهان عوض می‌شود. "
             "وب‌پنل، ربات و سرویس مشتریان مثل قبل کار می‌کند.",
}


def _switch_button(profile: ResellerProfile, switch: Switch, on: bool) -> InlineKeyboardButton:
    action = "ask" if on else "on"
    return InlineKeyboardButton(
        text=f"{'✅' if on else '⬜'} {LABELS[switch]}", callback_data=f"{PREFIX}:{int(profile.user_id)}:{switch}:{action}"
    )


def screen_markup(profile: ResellerProfile) -> InlineKeyboardMarkup:
    access, shop_id = current_access(profile), int(profile.user_id)
    rows = [[_switch_button(profile, "pages", access.pages)]]
    if access.pages:
        rows.append([_switch_button(profile, "login", access.login)])
    if profile.pg_password_rotation_enc:
        rows.append([InlineKeyboardButton(text="🔄 تکرار تغییر رمز پاسارگارد", callback_data=f"{PREFIX}:{shop_id}:retry")])
    rows.append([kb.back_button(None, f"adm:resellers:view:{shop_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def screen_text(profile: ResellerProfile, note: str = "") -> str:
    lines = [
        f"🔐 <b>دسترسی پاسارگارد</b> — <code>{html.escape(str(profile.pg_admin_username))}</code>", "",
        "صفحه‌ها: نماینده کاربرانش را از پنل و ربات ما می‌سازد و مدیریت می‌کند.",
        "ورود: نماینده با رمز خودش وارد سایت پاسارگارد هم می‌شود؛ برای فروش لازم نیست.",
    ]
    return "\n".join(lines + (["", note] if note else []))


async def _profile(callback: CallbackQuery, session: AsyncSession) -> ResellerProfile | None:
    shop_id = int((callback.data or "").split(":")[3])
    user = await session.get(BotUser, shop_id)
    profile = await load_reseller_profile(session, shop_id) if user and user.role == Role.RESELLER.value else None
    if profile is None or not (profile.pg_admin_username or "").strip():
        await callback.answer(NOT_FOUND, show_alert=True)
        return None
    return profile


async def _show(callback: CallbackQuery, profile: ResellerProfile, note: str = "") -> None:
    if callback.message:
        await safe_edit_text(callback.message, screen_text(profile, note), reply_markup=screen_markup(profile))


@router.callback_query(F.data.regexp(rf"^{PREFIX}:\d{{1,18}}$"))
@require_bot_owner_handler
@require_platform_rep_mgmt
async def open_access(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    if (profile := await _profile(callback, session)) is not None:
        await callback.answer()
        await _show(callback, profile)


@router.callback_query(F.data.regexp(rf"^{PREFIX}:\d{{1,18}}:retry$"))
@require_bot_owner_handler
@require_platform_rep_mgmt
async def retry_rotation(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    if (profile := await _profile(callback, session)) is not None:
        await callback.answer()
        outcome = await finish_pg_password_rotation(session, profile)
        await _show(callback, profile, STILL_PENDING if outcome == RotationOutcome.PENDING else ROTATED)


@router.callback_query(F.data.regexp(rf"^{PREFIX}:\d{{1,18}}:(pages|login):ask$"))
@require_bot_owner_handler
@require_platform_rep_mgmt
async def ask_close(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    if (profile := await _profile(callback, session)) is None:
        return
    await callback.answer()
    back = f"{PREFIX}:{int(profile.user_id)}"
    switch: Switch = "pages" if ":pages:" in str(callback.data) else "login"
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⛔ بستن دسترسی", callback_data=f"{back}:{switch}:off")], [kb.back_button(None, back)],
    ])
    if callback.message:
        await safe_edit_text(callback.message, screen_text(profile, CLOSE_QUESTIONS[switch]), reply_markup=markup)


@router.callback_query(F.data.regexp(rf"^{PREFIX}:\d{{1,18}}:(pages|login):(on|off)$"))
@require_bot_owner_handler
@require_platform_rep_mgmt
async def set_access(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    if (profile := await _profile(callback, session)) is None:
        return
    switch: Switch = "pages" if ":pages:" in str(callback.data) else "login"
    on = str(callback.data).endswith(":on")
    try:
        warning = await set_panel_switch(session, profile, switch, on=on)
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    await callback.answer("ذخیره شد")
    note = f"⚠️ {warning}" if warning else (LOGIN_OPENED if on and switch == "login" else "")
    await _show(callback, profile, note)
