"""«گزارش قطعی» under the support menu: the customer's outage report form, one message edited in place.

The shop is the bot the update arrived on (``reseller_owner_id``), never a value from a callback.
Callback data (``otg:``): ``s`` start, ``t:<step>:<i>`` toggle or pick choice ``i``, ``a:<step>``
all or none, ``n:<step>`` next, ``b:<step>`` back, ``e`` change operator and province, ``send``.
Choice indexes point into the form state; the chosen configs are read again from the customer's
active services before the report is stored.
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.outage_report_view import (
    EMPTY_PICK,
    OPERATORS,
    PROVINCE,
    STATE_KEY,
    SUMMARY,
    ReportFlow,
    done_screen,
    step_choices,
    step_screen,
    summary_screen,
)
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.outage_options import OutageOptionsError, customer_outage_options
from app.services.outage_reports import OutageError, ReportDraft, last_choices, submit_report
from app.services.outage_settings import OutagePolicy, outage_policy
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)
router = Router(name="outage_report")

FEATURE_OFF = "گزارش قطعی در این ربات فعال نیست."
FORM_EXPIRED = "این فرم قدیمی شده است؛ دوباره «گزارش قطعی» را بزنید."
CHANGED = "فهرست کانفیگ‌های شما تغییر کرده است؛ فرم را دوباره پر کنید."


async def _policy(session: AsyncSession) -> tuple[dict, OutagePolicy]:
    ui = await get_all_settings(session)
    return ui, outage_policy(ui)


async def _show(callback: CallbackQuery, flow: ReportFlow, step: str, ui: dict, policy: OutagePolicy) -> None:
    if step == SUMMARY:
        text, markup = summary_screen(flow, ui, notify_reporters=policy.notify_reporters)
    else:
        text, markup = step_screen(flow, step, policy, ui)
    await safe_edit_text(callback.message, text, reply_markup=markup)


async def _load(callback: CallbackQuery, state: FSMContext) -> ReportFlow | None:
    flow = ReportFlow.load((await state.get_data()).get(STATE_KEY))
    if flow is None:
        await callback.answer(FORM_EXPIRED, show_alert=True)
    return flow


async def _save(state: FSMContext, flow: ReportFlow) -> None:
    await state.update_data({STATE_KEY: flow.dump()})


def _parts(data: str | None) -> list[str]:
    return (data or "").split(":")[1:]


@router.callback_query(F.data == "otg:s")
async def outage_start(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, db_user: BotUser,
    reseller_owner_id: int | None = None,
) -> None:
    ui, policy = await _policy(session)
    if not policy.enabled:
        await callback.answer(FEATURE_OFF, show_alert=True)
        return
    try:
        options = await customer_outage_options(session, int(db_user.id), reseller_owner_id)
    except OutageOptionsError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer()
    flow = ReportFlow.start(options, policy, await last_choices(session, int(db_user.id)))
    await _save(state, flow)
    await _show(callback, flow, flow.first_step(), ui, policy)


@router.callback_query(F.data.regexp(r"^otg:t:[chop]:\d{1,3}$"))
async def outage_toggle(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    flow = await _load(callback, state)
    if flow is None:
        return
    _, step, raw = _parts(callback.data)
    ui, policy = await _policy(session)
    choices = step_choices(flow, step, policy)
    if int(raw) >= len(choices):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    await callback.answer()
    value = choices[int(raw)][0]
    if step == PROVINCE:
        flow.province = value
        await _save(state, flow)
        await _show(callback, flow, SUMMARY, ui, policy)
        return
    flow.toggle(step, value)
    await _save(state, flow)
    await _show(callback, flow, step, ui, policy)


@router.callback_query(F.data.regexp(r"^otg:a:[cho]$"))
async def outage_toggle_all(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    flow = await _load(callback, state)
    if flow is None:
        return
    step = _parts(callback.data)[1]
    ui, policy = await _policy(session)
    await callback.answer()
    flow.toggle_all(step, [value for value, _label in step_choices(flow, step, policy)])
    await _save(state, flow)
    await _show(callback, flow, step, ui, policy)


@router.callback_query(F.data.regexp(r"^otg:n:[cho]$"))
async def outage_next(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    flow = await _load(callback, state)
    if flow is None:
        return
    step = _parts(callback.data)[1]
    if not flow.picked(step):
        await callback.answer(EMPTY_PICK, show_alert=True)
        return
    await callback.answer()
    ui, policy = await _policy(session)
    await _show(callback, flow, flow.next_step(step), ui, policy)


@router.callback_query(F.data.regexp(r"^otg:b:[chopv]$"))
async def outage_back(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    flow = await _load(callback, state)
    if flow is None:
        return
    previous = flow.previous_step(_parts(callback.data)[1]) or flow.first_step()
    await callback.answer()
    ui, policy = await _policy(session)
    await _show(callback, flow, previous, ui, policy)


@router.callback_query(F.data == "otg:e")
async def outage_edit_location(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    flow = await _load(callback, state)
    if flow is None:
        return
    await callback.answer()
    flow.location_remembered = False
    await _save(state, flow)
    ui, policy = await _policy(session)
    await _show(callback, flow, OPERATORS, ui, policy)


@router.callback_query(F.data == "otg:send")
async def outage_send(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, db_user: BotUser,
    reseller_owner_id: int | None = None,
) -> None:
    flow = await _load(callback, state)
    if flow is None:
        return
    if not flow.ready():
        await callback.answer(EMPTY_PICK, show_alert=True)
        return
    ui, policy = await _policy(session)
    hosts = flow.chosen_hosts()
    try:
        options = await customer_outage_options(session, int(db_user.id), reseller_owner_id)
        if not set(hosts) <= {host for config in options.configs for host in config.host_ids}:
            raise OutageError(CHANGED)
        draft = ReportDraft(hosts=hosts, operators=tuple(flow.operators), province=flow.province, is_bulk=flow.is_bulk())
        result = await submit_report(session, user_id=int(db_user.id), shop_id=reseller_owner_id, draft=draft)
    except (OutageOptionsError, OutageError) as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer()
    await state.update_data({STATE_KEY: None})
    text, markup = done_screen(result.added, notify_reporters=policy.notify_reporters, ui=ui)
    await safe_edit_text(callback.message, text, reply_markup=markup)
