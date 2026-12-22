"""Bot: when a plan's service period starts, for the owner's plans and trial and for a shop's own plans.

Opened from the plan card (and the owner's trial screen). Every choice is one tap: «از لحظهٔ خرید» or
«از اولین اتصال», and for the latter the longest wait for that connection. A shop's choice is checked
against its PasarGuard role through ``plan_start`` before it is saved.
"""

from __future__ import annotations

import html
from dataclasses import replace

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.auth import is_platform_admin, resolve_bot_principal_bridge
from app.bot.handlers.shop_plan_fields import shop_quota_staff
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, Plan
from app.services import bot_feedback_texts as feedback
from app.services.plan_start import (
    HOST_STATUS_NOTE,
    WAIT_DAY_CHOICES,
    PlanStart,
    change_plan_start,
    plan_start,
    plan_start_status,
    wait_label,
)
from app.services.reseller_access import load_reseller_actor
from app.services.resellers import has_bot_perm
from app.services.shop_scope import is_platform_admin as staff_is_platform_admin

router = Router(name="plan_start_bot")

PREFIX = "pst:"
VIEW = f"{PREFIX}v:"
MODE = f"{PREFIX}m:"
WAIT = f"{PREFIX}w:"
# ``0`` in callback data is «no cap» on the wait.
NO_CAP = 0
OPEN_LABEL = "▶️ شروع زمان سرویس"
OWNER_TRIAL_SCREEN = "adm:plans:kind:users:trial"


def open_start_row(plan: Plan) -> list[InlineKeyboardButton]:
    """The plan card's button to this screen."""
    return [InlineKeyboardButton(text=OPEN_LABEL, callback_data=f"{VIEW}{int(plan.id)}")]


def _card(plan: Plan) -> str:
    if plan.owner_reseller_id:
        return f"res:plan:view:{int(plan.id)}"
    return OWNER_TRIAL_SCREEN if plan.is_trial else f"adm:plan:view:{int(plan.id)}"


def _parse(data: str | None, prefix: str) -> tuple[int, int] | None:
    """``(value, plan_id)`` from ``<prefix><value>:<plan_id>``; ``None`` for anything else."""
    value, _, raw_id = (data or "").removeprefix(prefix).partition(":")
    if not value.isdigit() or not raw_id.isdigit():
        return None
    return int(value), int(raw_id)


async def _owner_plan(session: AsyncSession, db_user: BotUser, plan_id: int) -> Plan | None:
    bridge = await resolve_bot_principal_bridge(session, db_user, is_reseller_bot=False)
    if bridge is None or not staff_is_platform_admin(bridge.staff):
        return None
    plan = await session.get(Plan, int(plan_id))
    return plan if plan is not None and plan.owner_reseller_id is None else None


async def _editable_plan(
    session: AsyncSession, db_user: BotUser, plan_id: int, *, is_reseller_bot: bool, reseller_owner_id: int | None
) -> tuple[Plan | None, dict | None]:
    """(plan, role staff) when the person may edit plans of the catalog ``plan`` is in; else ``(None, None)``.

    The owner's plans are delivered by the owner's panel account, so they need no role check
    (``staff`` is ``None``); a shop's plan is checked against the shop's PasarGuard admin.
    """
    if not is_reseller_bot and is_platform_admin(db_user):
        return await _owner_plan(session, db_user, plan_id), None
    owner_id, profile = await load_reseller_actor(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not owner_id or profile is None or not has_bot_perm(profile, "plans"):
        return None, None
    plan = await session.get(Plan, int(plan_id))
    if plan is None or plan.owner_reseller_id != owner_id or plan.is_trial:
        return None, None
    return plan, shop_quota_staff(profile)


def _mark(selected: bool, label: str) -> str:
    return f"✅ {label}" if selected else label


def _wait_rows(plan: Plan, start: PlanStart) -> list[list[InlineKeyboardButton]]:
    pid = int(plan.id)
    buttons = [
        InlineKeyboardButton(text=_mark(start.wait_days is None, "بدون سقف"), callback_data=f"{WAIT}{NO_CAP}:{pid}"),
        *(
            InlineKeyboardButton(text=_mark(start.wait_days == days, wait_label(days)), callback_data=f"{WAIT}{days}:{pid}")
            for days in WAIT_DAY_CHOICES
        ),
    ]
    return [buttons[index:index + 4] for index in range(0, len(buttons), 4)]


def _screen(plan: Plan) -> tuple[str, InlineKeyboardMarkup]:
    pid = int(plan.id)
    start = plan_start(plan)
    lines = [f"▶️ <b>{html.escape(plan.name or '')}</b>", "", f"شروع زمان سرویس: {plan_start_status(plan)}"]
    rows: list[list[InlineKeyboardButton]] = []
    if plan.pg_template_id:
        lines.append("این پلن از تمپلیت ساخته می‌شود و زمان شروع را تمپلیت تعیین می‌کند.")
    else:
        lines.append("از اولین اتصال: مدت پلن از اولین اتصال مشتری شمرده می‌شود.")
        rows.append([
            InlineKeyboardButton(text=_mark(not start.on_first_connect, "از لحظهٔ خرید"), callback_data=f"{MODE}0:{pid}"),
            InlineKeyboardButton(text=_mark(start.on_first_connect, "از اولین اتصال"), callback_data=f"{MODE}1:{pid}"),
        ])
        if start.on_first_connect:
            lines.append(
                "\n<b>حداکثر انتظار برای اتصال</b>\nپس از این مهلت، پاسارگارد طبق تنظیم on-hold timeout خودش "
                "سرویس را شروع، غیرفعال یا حذف می‌کند."
            )
            lines.append(f"\n⚠️ {html.escape(HOST_STATUS_NOTE)}")
            rows.extend(_wait_rows(plan, start))
    rows.append([kb.back_button(None, _card(plan))])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def _show(callback: CallbackQuery, plan: Plan) -> None:
    if callback.message:
        text, markup = _screen(plan)
        await safe_edit_text(callback.message, text, reply_markup=markup)


@router.callback_query(F.data.startswith(VIEW))
async def start_view(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    raw_id = (callback.data or "").removeprefix(VIEW)
    plan, _staff = (None, None)
    if raw_id.isdigit():
        plan, _staff = await _editable_plan(
            session, db_user, int(raw_id), is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
        )
    if plan is None:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    await _show(callback, plan)


async def _save(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, parsed: tuple[int, int] | None, *,
    change: str, is_reseller_bot: bool, reseller_owner_id: int | None,
) -> None:
    """Apply one tap (``change`` is ``mode`` or ``wait``); scope and role are checked at the write."""
    plan, staff = (None, None)
    if parsed is not None:
        plan, staff = await _editable_plan(
            session, db_user, parsed[1], is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
        )
    if plan is None or plan.pg_template_id:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    value = parsed[0]
    current = plan_start(plan)
    try:
        if change == "mode":
            start = replace(current, on_first_connect=value == 1)
        else:
            start = replace(current, wait_days=None if value == NO_CAP else value)
        await change_plan_start(staff, plan, start, session=session)
    except ValueError as exc:
        await session.rollback()
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    await session.commit()
    await callback.answer(feedback.SAVED)
    await _show(callback, plan)


@router.callback_query(F.data.regexp(r"^pst:m:[01]:\d+$"))
async def start_mode(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    await _save(
        callback, session, db_user, _parse(callback.data, MODE), change="mode",
        is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
    )


@router.callback_query(F.data.regexp(r"^pst:w:\d{1,3}:\d+$"))
async def start_wait(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    parsed = _parse(callback.data, WAIT)
    if parsed is not None and parsed[0] != NO_CAP and parsed[0] not in WAIT_DAY_CHOICES:
        parsed = None
    await _save(
        callback, session, db_user, parsed, change="wait",
        is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id,
    )
