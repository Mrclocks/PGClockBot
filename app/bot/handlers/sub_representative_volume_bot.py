"""Owner bot: a sub-representative's volume, user cap and groups, changed as in the web panel.

``representative_desk`` checks the sub-representative named in a callback again on every tap.
"""

from __future__ import annotations

import html
import logging
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.auth import (
    is_bot_owner_principal,
    platform_can_manage_representatives,
    require_bot_owner_handler,
    require_platform_rep_mgmt,
)
from app.bot.form_wizard import BotContext, Wizard, register_wizard, start_wizard
from app.bot.handlers.account_hold_bot import owner_staff
from app.bot.handlers.child_renewal_bot import renewal_wizard
from app.bot.handlers.reseller_reps import (
    END_LABELS,
    END_STEP,
    GROUP_STEP,
    PERIOD_STEP,
    PERMISSION_STEP,
    SHARE_LABELS,
    asks_period,
    assert_form_opens,
    change_child_end,
    change_child_groups,
    change_child_permissions,
    change_child_share,
    price_summary,
    room_intro,
    share_steps,
)
from app.bot.handlers.sub_representatives_bot import APPLYING, CONFIRMATIONS, FAILED, card_text
from app.bot.representative_check_entries import CHILD_VOLUME_PREFIX
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import representative_desk as desk
from app.services.db_safe import rollback_quiet
from app.services.principal_lifecycle import PrincipalLifecycleError
from app.services.user_errors import domain_error_text

logger = logging.getLogger(__name__)
router = Router(name="sub-representative-volume")

TAKEN_BACK = "✅ حجم فروخته‌نشده به پلن نمایندهٔ بالادست برگشت."


async def _owner(session: AsyncSession, context: BotContext) -> dict[str, Any] | None:
    """The platform owner as staff, on the platform bot only."""
    if not await is_bot_owner_principal(session, context.db_user, is_reseller_bot=context.is_reseller_bot):
        return None
    return await owner_staff(session, context.db_user) if await platform_can_manage_representatives() else None


OWNER_SHARE_WIZARD = register_wizard(Wizard(
    key="kidown", title="حجم و کاربر زیرمجموعه", steps=(*share_steps("پلن نمایندهٔ بالادست"), PERIOD_STEP),
    authorize=_owner, submit=change_child_share, load_intro=room_intro,
    back=lambda _staff: "adm:resellers:list:0", labels=SHARE_LABELS, load_initial=asks_period, load_summary=price_summary,
))

OWNER_GROUPS_WIZARD = register_wizard(Wizard(
    key="kidogrp", title="گروه‌های زیرمجموعه", steps=(GROUP_STEP,),
    authorize=_owner, submit=change_child_groups, back=lambda _staff: "adm:resellers:list:0",
))

OWNER_END_WIZARD = register_wizard(Wizard(
    key="kidoend", title="زمان زیرمجموعه", steps=(END_STEP,),
    authorize=_owner, submit=change_child_end, back=lambda _staff: "adm:resellers:list:0", labels=END_LABELS,
))
OWNER_PERMISSIONS_WIZARD = register_wizard(Wizard(
    key="kidoperm", title="دسترسی‌های زیرمجموعه", steps=(PERMISSION_STEP,),
    authorize=_owner, submit=change_child_permissions, back=lambda _staff: "adm:resellers:list:0",
))
OWNER_RENEW_WIZARD = renewal_wizard("kidoren", _owner, lambda _staff: "adm:resellers:list:0")
# Actions that open a form; each form checks the sub-representative again when it is saved.
FORMS = {
    "go": OWNER_SHARE_WIZARD, "end": OWNER_END_WIZARD, "groups": OWNER_GROUPS_WIZARD, "perms": OWNER_PERMISSIONS_WIZARD,
    "renew": OWNER_RENEW_WIZARD,
}


def _button(text: str, action: str, principal_id: int) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=f"{CHILD_VOLUME_PREFIX}:{action}:{int(principal_id)}")


def volume_markup(card: desk.ChildCard) -> InlineKeyboardMarkup:
    pid = card.principal_id
    rows = [[_button("📦 تغییر حجم و کاربر", "ask" if card.earlier_note else "go", pid)]]
    if card.in_family:
        rows.append([_button("🔄 تمدید", "renew", pid), _button("⏳ زمان", "end", pid)])
    rows.append([_button("🧩 گروه‌ها", "groups", pid), _button("🛡 دسترسی‌ها", "perms", pid)])
    if card.unsold_gb:
        rows.append([_button("↩️ پس گرفتن حجم نفروخته", "askback", pid)])
    rows.append([kb.back_button(None, f"adm:resellers:view:{card.shop_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _question_markup(yes: str, action: str, principal_id: int) -> InlineKeyboardMarkup:
    back = f"{CHILD_VOLUME_PREFIX}:view:{int(principal_id)}"
    return InlineKeyboardMarkup(inline_keyboard=[[_button(yes, action, principal_id)], [kb.back_button(None, back)]])


async def _screen(session: AsyncSession, staff: dict[str, Any], action: str, pid: int) -> tuple[str, InlineKeyboardMarkup]:
    """What to show for ``action``; taking volume back happens here, before its card is read."""
    note = ""
    if action == "back":
        result = await desk.take_back(session, staff, pid)
        note = f"\n\n{TAKEN_BACK}" + ("" if result.applied else APPLYING)
    card = await desk.child_card(session, await desk.managed_family(session, staff, pid))
    name = f"👤 <code>{html.escape(card.username)}</code>\n\n"
    if action == "ask":
        return name + card.earlier_note, _question_markup(CONFIRMATIONS["share"][1], "go", pid)
    if action == "askback":
        question = "حجم و کاربری که این نماینده نفروخته و مصرف نکرده به پلن بالادست برگردد؟ سرویس مشتریانش تغییر نمی‌کند."
        return name + question, _question_markup(CONFIRMATIONS["back"][1], "back", pid)
    return card_text(card) + note, volume_markup(card)


async def _run(callback: CallbackQuery, session: AsyncSession, state: FSMContext, staff: dict[str, Any]) -> None:
    action, raw_id = str(callback.data).rsplit(":", 2)[1:]
    if action in FORMS:
        await assert_form_opens(session, staff, action, int(raw_id))
        await start_wizard(callback, state, session, wizard=FORMS[action], actor=staff, initial={"principal_id": int(raw_id)})
        return
    text, markup = await _screen(session, staff, action, int(raw_id))
    if callback.message:
        await safe_edit_text(callback.message, text, reply_markup=markup)


@router.callback_query(F.data.regexp(rf"^{CHILD_VOLUME_PREFIX}:(view|ask|go|renew|end|groups|perms|askback|back):\d{{1,9}}$"))
@require_bot_owner_handler
@require_platform_rep_mgmt
async def child_volume(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext) -> None:
    try:
        await _run(callback, session, state, await owner_staff(session, db_user) or {})
    except (ValueError, PrincipalLifecycleError) as exc:
        await rollback_quiet(session)
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    except (SQLAlchemyError, OSError):
        logger.exception("sub-representative volume action failed")
        await rollback_quiet(session)
        await callback.answer(FAILED, show_alert=True)
        return
    await callback.answer()
