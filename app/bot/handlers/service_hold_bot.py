"""Bot: turn one customer service off with its time kept, or back on.

The same service as the web panel does the work, with the same checks. Who acts comes from the
bot the update arrived on (see ``account_hold_bot.hold_actor``). The service id in the callback is
re-checked against the acting scope by the service on every step, including the step that runs
after the reason is typed.
"""

from __future__ import annotations

import html
import logging
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.handlers.account_hold_bot import hold_actor
from app.db.models import BotUser, UserService
from app.services import bot_feedback_texts as feedback
from app.services.authz import is_explicit_owner_staff
from app.services.db_safe import rollback_quiet
from app.services.service_hold_access import service_target
from app.services.service_holds import StaffHoldRow, hold_service, release_service, staff_hold_rows

logger = logging.getLogger(__name__)
router = Router(name="service_hold_bot")

PREFIX = kb.SERVICE_HOLD_PREFIX
FAILED = "انجام نشد؛ کمی بعد دوباره تلاش کنید"
ASK_REASON = "⛔ علت غیرفعال‌سازی این سرویس را بفرستید (حداقل ۳ حرف).\nاین علت برای مشتری هم فرستاده می‌شود."
DISABLED_DONE = "⛔ سرویس غیرفعال شد؛ زمان باقی‌مانده‌اش حفظ می‌شود."
ENABLED_DONE = "✅ سرویس در حال فعال‌سازی دوباره است؛ زمان حفظ‌شده برمی‌گردد."
MAX_ID_DIGITS = 12


class ServiceHoldStates(StatesGroup):
    reason = State()


def _service_id(data: str | None, *, verb: str) -> int | None:
    """``shb:<id>`` when ``verb`` is empty, else ``shb:<verb>:<id>``; None for anything else."""
    parts = (data or "").split(":")
    expected = [PREFIX, verb] if verb else [PREFIX]
    if len(parts) != len(expected) + 1 or parts[:-1] != expected:
        return None
    raw = parts[-1]
    return int(raw) if raw.isdigit() and len(raw) <= MAX_ID_DIGITS else None


def _back(staff: dict[str, Any], service: UserService) -> InlineKeyboardButton:
    """Back to the service card this screen was opened from."""
    ids = f"{int(service.bot_user_id)}:{int(service.id)}"
    return kb.back_button(None, f"adm:users:svc:{ids}" if is_explicit_owner_staff(staff) else f"res:svc:{ids}")


async def _scoped_service(session: AsyncSession, staff: dict[str, Any] | None, service_id: int | None) -> UserService | None:
    if staff is None or not service_id:
        return None
    try:
        return (await service_target(session, staff, service_id)).service
    except (PermissionError, ValueError):
        return None


def _screen_text(service: UserService, hold: StaffHoldRow | None) -> str:
    name = html.escape(service.pg_username or str(service.id))
    if hold is None:
        return (f"سرویس <code>{name}</code> فعال است.\n"
                "با غیرفعال‌سازی، سرویس خاموش و زمانش ثابت می‌ماند؛ مشتری علت را می‌بیند و هیچ کاری روی سرویس نمی‌تواند انجام دهد.")
    lines = [f"سرویس <code>{name}</code>", hold.label]
    if hold.reason:
        lines.append(f"علت: {html.escape(hold.reason)}")
    if not hold.releasable:
        lines.append("این غیرفعال‌سازی را مالک یا فروشگاه دیگری انجام داده است.")
    return "\n".join(lines)


def _screen_markup(staff: dict[str, Any], service: UserService, hold: StaffHoldRow | None) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if hold is None:
        rows.append([InlineKeyboardButton(text="⛔ غیرفعال کن", callback_data=f"{PREFIX}:d:{int(service.id)}")])
    elif hold.releasable and hold.status in ("applying", "held"):
        rows.append([InlineKeyboardButton(text="✅ فعال‌سازی دوباره", callback_data=f"{PREFIX}:e:{int(service.id)}")])
    rows.append([_back(staff, service)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data.regexp(rf"^{PREFIX}:\d+$"))
async def shb_show(callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
                   is_reseller_bot: bool = False, reseller_owner_id: int | None = None) -> None:
    staff = await hold_actor(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    service = await _scoped_service(session, staff, _service_id(callback.data, verb=""))
    if service is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    hold = (await staff_hold_rows(session, staff, [int(service.id)])).get(int(service.id))
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(_screen_text(service, hold), reply_markup=_screen_markup(staff, service, hold))


@router.callback_query(F.data.regexp(rf"^{PREFIX}:d:\d+$"))
async def shb_ask_reason(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser,
                         is_reseller_bot: bool = False, reseller_owner_id: int | None = None) -> None:
    staff = await hold_actor(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    service = await _scoped_service(session, staff, _service_id(callback.data, verb="d"))
    if service is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    await callback.answer()
    await state.set_state(ServiceHoldStates.reason)
    await state.update_data(shb_service=int(service.id))
    if callback.message:
        await callback.message.edit_text(ASK_REASON, reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_back(staff, service)]]))


@router.message(ServiceHoldStates.reason, F.text)
async def shb_disable(message: Message, state: FSMContext, session: AsyncSession, db_user: BotUser,
                      is_reseller_bot: bool = False, reseller_owner_id: int | None = None) -> None:
    data = await state.get_data()
    await state.clear()
    service_id = int(data.get("shb_service") or 0)
    await _run(message, session, db_user, service_id,
               lambda staff: hold_service(session, staff, service_id, message.text), DISABLED_DONE,
               is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)


@router.callback_query(F.data.regexp(rf"^{PREFIX}:e:\d+$"))
async def shb_enable(callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
                     is_reseller_bot: bool = False, reseller_owner_id: int | None = None) -> None:
    await callback.answer()
    service_id = _service_id(callback.data, verb="e") or 0
    if callback.message:
        await _run(callback.message, session, db_user, service_id,
                   lambda staff: release_service(session, staff, service_id), ENABLED_DONE,
                   is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)


async def _run(message: Message, session: AsyncSession, db_user: BotUser, service_id: int, call: Any,
               done: str, *, is_reseller_bot: bool, reseller_owner_id: int | None) -> None:
    staff = await hold_actor(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    service = await _scoped_service(session, staff, service_id)
    if staff is None or service is None:
        await message.answer(feedback.NO_ACCESS)
        return
    markup = InlineKeyboardMarkup(inline_keyboard=[[_back(staff, service)]])
    try:
        await call(staff)
    except PermissionError:
        await message.answer(feedback.NO_ACCESS)
        return
    except ValueError as exc:
        await message.answer(html.escape(str(exc)), reply_markup=markup)
        return
    except Exception:
        logger.exception("service hold bot action failed service=%s", service_id)
        await rollback_quiet(session)
        await message.answer(FAILED, reply_markup=markup)
        return
    await message.answer(done, reply_markup=markup)
