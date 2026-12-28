"""Owner bot: what needs a look among the representatives, as the web list warns about it.

Risky PasarGuard roles with their one-tap repair, the ready-made role, and sub-representatives
without a volume.
"""

from __future__ import annotations

import html
import logging
from collections.abc import Sequence

import httpx
from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.auth import require_bot_owner_handler, require_platform_rep_mgmt
from app.bot.representative_check_entries import CHECK_CALLBACK, CHILD_VOLUME_PREFIX
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_number
from app.services.pasarguard import PasarGuardError, get_pg
from app.services.pg_role_admin import RoleRefused
from app.services.pg_role_ceiling import RoleCeilingError
from app.services.representative_role import add_safe_role
from app.services.representative_rights import Keeper, keepers
from app.services.representative_warnings import RiskyRole, UncappedChild, make_role_safe, risky_roles, uncapped_children

logger = logging.getLogger(__name__)
router = Router(name="representative-check")

SHOWN = 10
PANEL_SILENT = "⚠️ پاسارگارد پاسخ نداد؛ نقش‌ها بررسی نشد."
FAILED = "⚠️ پاسارگارد این تغییر را تأیید نکرد؛ اگر هشدار ماند دوباره تلاش کنید."
ADDED = "✅ نقش امن «نماینده» در پاسارگارد آماده است."
ALL_GOOD = "✅ همه‌چیز درست است."
QUESTION = (
    "دسترسی‌های خطرناک از نقش نماینده‌ها برداشته شود؟ سقف‌ها، گروه‌ها و قالب‌های مجازشان تغییر نمی‌کند. "
    "اگر ادمین دیگری همین نقش را دارد، برای نماینده‌ها یک نقش جدا ساخته می‌شود."
)


def _names(names: list[str]) -> str:
    shown = "، ".join(f"<code>{html.escape(name)}</code>" for name in names[:SHOWN])
    return shown + (f" و {format_number(len(names) - SHOWN)} نفر دیگر" if len(names) > SHOWN else "")


def check_text(
    roles: list[RiskyRole] | None, children: list[UncappedChild], note: str = "", *, kept: Sequence[Keeper] = (),
) -> str:
    lines = ["🛡 <b>بررسی نمایندگان</b>", ""]
    if roles is None:
        lines += [PANEL_SILENT, ""]
    for role in (roles or [])[:SHOWN]:
        risks = html.escape("، ".join(role.risks))
        lines += [f"⚠️ نقش «{html.escape(role.name)}» امن نیست: {risks}.", f"نماینده‌ها: {_names(role.usernames)}", ""]
    if children:
        lines += [
            "ℹ️ این زیرنماینده‌ها از قبل بدون سقف حجم ساخته شده‌اند و مثل گذشته کار می‌کنند. برای محدود کردن "
            "فروششان، روی هر کدام بزنید و حجم بدهید:",
            _names([child.username for child in children]), "",
        ]
    if kept:
        lines += [
            "ℹ️ این نماینده‌ها از قبل اجازهٔ ساخت زیرمجموعه دارند ولی پلنشان ندارد؛ با تغییر پلن برداشته می‌شود. "
            "برای ماندن آن، «ساخت زیرمجموعه» را در پلنشان روشن کنید:",
            _names([keeper.username for keeper in kept]), "",
        ]
    if roles == [] and not children and not kept:
        lines += [ALL_GOOD, ""]
    return "\n".join([*lines, note]).strip()


def check_markup(roles: list[RiskyRole] | None, children: Sequence[UncappedChild] = ()) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=f"🛡 امن کردن «{role.name[:30]}»", callback_data=f"{CHECK_CALLBACK}:ask:{role.role_id}")]
        for role in (roles or [])[:SHOWN]
    ]
    rows += [
        [InlineKeyboardButton(text=f"📦 {child.username[:40]}", callback_data=f"{CHILD_VOLUME_PREFIX}:view:{child.principal_id}")]
        for child in children[:SHOWN]
    ]
    rows.append([InlineKeyboardButton(text="✨ ساخت نقش آمادهٔ نماینده", callback_data=f"{CHECK_CALLBACK}:add")])
    rows.append([kb.back_button(None, "adm:resellers:list:0")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _read_roles(session: AsyncSession) -> list[RiskyRole] | None:
    """The risky roles, or None while the panel does not answer."""
    try:
        admins, roles = await get_pg().get_admins(), await get_pg().get_admin_roles_with_limits()
    except (PasarGuardError, httpx.HTTPError, OSError):
        logger.warning("representative roles could not be read", exc_info=True)
        return None
    return await risky_roles(session, admins or [], roles or [])


async def _show(callback: CallbackQuery, session: AsyncSession, note: str = "") -> None:
    roles = await _read_roles(session)
    children = await uncapped_children(session)
    if callback.message:
        markup = check_markup(roles, children)
        await safe_edit_text(callback.message, check_text(roles, children, note, kept=await keepers(session)), reply_markup=markup)


@router.callback_query(F.data == CHECK_CALLBACK)
@require_bot_owner_handler
@require_platform_rep_mgmt
async def open_check(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    await callback.answer()
    await _show(callback, session)


@router.callback_query(F.data.regexp(rf"^{CHECK_CALLBACK}:ask:\d{{1,9}}$"))
@require_bot_owner_handler
@require_platform_rep_mgmt
async def ask_make_safe(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    await callback.answer()
    role_id = str(callback.data).rsplit(":", 1)[-1]
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🛡 امن کردن نقش", callback_data=f"{CHECK_CALLBACK}:fix:{role_id}")],
        [kb.back_button(None, CHECK_CALLBACK)],
    ])
    if callback.message:
        await safe_edit_text(callback.message, QUESTION, reply_markup=markup)


@router.callback_query(F.data.regexp(rf"^{CHECK_CALLBACK}:(add|fix:\d{{1,9}})$"))
@require_bot_owner_handler
@require_platform_rep_mgmt
async def change_roles(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    await callback.answer()
    action = str(callback.data).removeprefix(f"{CHECK_CALLBACK}:")
    try:
        if action == "add":
            await add_safe_role(get_pg())
            note = ADDED
        else:
            note = f"✅ {html.escape(await make_role_safe(session, get_pg(), int(action.split(':')[1])))}"
    except (RoleRefused, RoleCeilingError) as exc:
        note = f"⚠️ {html.escape(str(exc))}"
    except (PasarGuardError, httpx.HTTPError, OSError):
        logger.warning("representative role change not confirmed", exc_info=True)
        await rollback_quiet(session)
        note = FAILED
    await _show(callback, session, note)
