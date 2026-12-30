"""Deliver a hand sale from its deposit record in the bot: find the customer, pick a plan or a service, confirm.

Needs ``deposits`` and the same panel rights as the customer screens, checked again when the button is tapped.
Rules live in ``app.services.deposit_delivery``.

Callback data: ``dep:d:<record>`` ask for the customer, ``dep:c:<record>:<user>:<n|w>`` plans or services,
``dep:o:<record>:<user>:<n|w>:<plan or service>`` confirm, ``dep:G:…`` deliver, ``dep:y:<record>`` allow a retry.
"""

from __future__ import annotations

import html
from dataclasses import replace
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.deposit_common import ID, Rows, actor_of, button, deposit_actor, markup_of, show, staff_actor
from app.bot.deposit_entries import DEPOSIT_ROOT
from app.bot.feature_actor import FeatureActor
from app.bot.handlers.action_reason import ask_reason, take_reason
from app.bot.handlers.deposit_bot import render_record
from app.bot.nav_input import CancelEntry, ask_text, finish_text_step, register_cancel_code
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services import deposit_delivery as delivery
from app.services import deposit_ledger as ledger
from app.services.bot_principal_identity import shop_bot_panel_staff
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_message, info_block, kv_line
from app.services.list_query import normalize_search_q
from app.services.numbers import to_fa_digits
from app.services.reseller_access import load_reseller_actor
from app.services.shop_manual_adjust import parse_reason

router = Router(name="deposit_delivery_bot")

CANCEL_CODE = "dep_deliver"
RECORD_KEY = "dep_record"
SEARCH_MAX = 64
PLANS_SHOWN = 30
NEW, RENEW = "n", "w"


class DepositDeliveryInput(StatesGroup):
    customer = State()


def _name(user: BotUser) -> str:
    return user.full_name or user.username or str(user.telegram_id)


async def delivery_actor(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, *, is_reseller_bot: bool, reseller_owner_id: int | None
) -> FeatureActor | None:
    """The actor with the shop's live panel rights, or ``None`` after telling them they may not."""
    actor = await deposit_actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return None
    if actor.shop_id is not None:
        _owner, profile = await load_reseller_actor(
            session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
        )
        staff = await shop_bot_panel_staff(session, profile=profile, db_user=db_user) if profile else None
        actor = replace(actor, staff=staff or {})
    if not actor.staff or not delivery.may_deliver(actor.staff):
        await callback.answer(delivery.DENIED, show_alert=True)
        return None
    return actor


@router.callback_query(F.data.regexp(rf"^{DEPOSIT_ROOT}:d:{ID}$"))
async def ask_customer(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await delivery_actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    record_id = int(callback.data.split(":")[2])
    try:
        record = await ledger.get_record(session, actor.shop_id, record_id)
        if not delivery.is_deliverable(record):
            raise ledger.DepositError(delivery.ALREADY_STARTED)
    except ledger.DepositError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer()
    await state.update_data({RECORD_KEY: record_id})
    await ask_text(
        callback, state, prompt="👤 نام، یوزرنیم یا شناسهٔ تلگرام مشتری را بفرستید.", cancel_code=CANCEL_CODE,
        fsm_state=DepositDeliveryInput.customer, edit=True, return_to=f"{DEPOSIT_ROOT}:v:{record_id}",
    )


@router.message(DepositDeliveryInput.customer, F.text)
async def customer_typed(
    message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await actor_of(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    record_id = (await state.get_data()).get(RECORD_KEY)
    if actor is None or not record_id:
        await state.set_state(None)
        await message.answer(feedback.NO_ACCESS if actor is None else feedback.INVALID)
        return
    try:
        record = await ledger.get_record(session, actor.shop_id, int(record_id))
    except ledger.DepositError as exc:
        await state.set_state(None)
        await message.answer(str(exc))
        return
    query = normalize_search_q(message.text)[:SEARCH_MAX]
    found = await delivery.find_customers(session, actor.shop_id, query) if query else []
    if not found:
        await message.answer("مشتری‌ای با این مشخصات پیدا نشد. دوباره بفرستید.")
        return
    await state.set_state(None)
    kind = RENEW if record.purpose == "renew" else NEW
    rows: Rows = [[button(f"👤 {_name(user)}", f"{DEPOSIT_ROOT}:c:{record.id}:{user.id}:{kind}")] for user in found]
    await finish_text_step(
        message, state, text="👤 مشتری را انتخاب کنید:", inline=markup_of(rows, f"{DEPOSIT_ROOT}:v:{record.id}")
    )


def _choice_rows(choices: delivery.DeliveryChoices, record_id: int, kind: str) -> Rows:
    prefix = f"{record_id}:{choices.customer.id}"
    tabs = [
        button(f"{'✅ ' if kind == key else ''}{label}", f"{DEPOSIT_ROOT}:c:{prefix}:{key}")
        for key, label, is_open in ((NEW, "سرویس تازه", choices.can_create), (RENEW, "تمدید", bool(choices.services)))
        if is_open
    ]
    items = (
        [(service.pg_username or str(service.id), service.id) for service in choices.services]
        if kind == RENEW else [(plan.name, plan.id) for plan in choices.plans[:PLANS_SHOWN] if choices.can_create]
    )
    return [tabs, *([button(label, f"{DEPOSIT_ROOT}:o:{prefix}:{kind}:{item_id}")] for label, item_id in items)]


@router.callback_query(F.data.regexp(rf"^{DEPOSIT_ROOT}:c:{ID}:{ID}:[nw]$"))
async def pick_item(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await delivery_actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    record_id, user_id = (int(part) for part in callback.data.split(":")[2:4])
    kind = callback.data.rsplit(":", 1)[1]
    try:
        await ledger.get_record(session, actor.shop_id, record_id)
        choices = await delivery.delivery_choices(session, actor.staff, actor.shop_id, user_id)
    except ledger.DepositError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer()
    if kind == RENEW and not choices.services:
        kind = NEW
    rows = _choice_rows(choices, record_id, kind)
    ask = "کدام سرویس با پلن خودش تمدید شود؟" if kind == RENEW else "کدام پلن ساخته شود؟"
    if nothing := delivery.no_choice_text(choices):
        ask = nothing
    elif len(rows) == 1:
        ask = "ساخت سرویس تازه ممکن نیست؛ «تمدید» را بزنید."
    text = format_message("🚚 تحویل سرویس", f"👤 {html.escape(_name(choices.customer))}\n\n{ask}")
    await show(callback, text, [row for row in rows if row], f"{DEPOSIT_ROOT}:v:{record_id}")


def _chosen(choices: delivery.DeliveryChoices, kind: str, item_id: int) -> str:
    items = choices.services if kind == RENEW else choices.plans
    item = next((found for found in items if int(found.id) == item_id), None)
    if item is None:
        raise ledger.DepositError(delivery.PLAN_GONE if kind == NEW else "این سرویس پیدا نشد")
    return item.pg_username if kind == RENEW else item.name


@router.callback_query(F.data.regexp(rf"^{DEPOSIT_ROOT}:[oG]:{ID}:{ID}:[nw]:{ID}$"))
async def confirm_or_deliver(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await delivery_actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    _root, step, raw_record, raw_user, kind, raw_item = callback.data.split(":")
    record_id, user_id, item_id = int(raw_record), int(raw_user), int(raw_item)
    try:
        if step == "G":
            await callback.answer("در حال تحویل…")
            request = delivery.DeliveryRequest(
                user_id, plan_id=item_id if kind == NEW else None, service_id=item_id if kind == RENEW else None
            )
            await delivery.deliver(session, actor.staff, actor.shop_id, record_id, request, actor=staff_actor(actor))
            await render_record(callback, session, actor, record_id)
            return
        record = await ledger.get_record(session, actor.shop_id, record_id)
        choices = await delivery.delivery_choices(session, actor.staff, actor.shop_id, user_id)
        chosen = _chosen(choices, kind, item_id)
    except ValueError as exc:
        await rollback_quiet(session)
        if step == "G":
            rows: Rows = [[button("🧾 دیدن واریز", f"{DEPOSIT_ROOT}:v:{record_id}")]]
            await show(callback, f"❌ {html.escape(str(exc))}", rows, f"{DEPOSIT_ROOT}:v:{record_id}")
        else:
            await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer()
    lines = info_block([
        kv_line("🧾", "واریز", to_fa_digits(record.id)),
        kv_line("👤", "مشتری", html.escape(_name(choices.customer))),
        kv_line("📦", "تمدید سرویس" if kind == RENEW else "سرویس تازه", html.escape(chosen or "—")),
    ])
    rows = [[button("✅ تحویل بده", callback.data.replace(f"{DEPOSIT_ROOT}:o:", f"{DEPOSIT_ROOT}:G:", 1))]]
    text = format_message("🚚 تحویل سرویس", f"{lines}\n\nاز کیف پول مشتری چیزی کم نمی‌شود. انجام شود؟")
    await show(callback, text, rows, f"{DEPOSIT_ROOT}:c:{record_id}:{user_id}:{kind}")


@router.callback_query(F.data.regexp(rf"^{DEPOSIT_ROOT}:y:{ID}$"))
async def allow_retry(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext | None = None,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await delivery_actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    reason = await take_reason(state, callback)
    if reason is None:
        await ask_reason(callback, state, label="در پنل دیده‌اید سرویسی ساخته یا تمدید نشده؟ نتیجهٔ بررسی")
        return
    record_id = int(callback.data.split(":")[2])
    try:
        await delivery.allow_retry(session, actor.shop_id, record_id, reason=parse_reason(reason), actor=staff_actor(actor))
        await render_record(callback, session, actor, record_id)
    except ValueError as exc:
        await rollback_quiet(session)
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer("می‌توانید دوباره تحویل بدهید ✅", show_alert=True)


async def _reopen(message: Message, _session: AsyncSession, _db_user: BotUser, _state: FSMContext, **_kw: Any) -> None:
    """Only when the record's screen cannot be replayed: a button back to it."""
    record_id = (await _state.get_data()).get(RECORD_KEY)
    if record_id:
        await message.answer("تحویل لغو شد.", reply_markup=markup_of([], f"{DEPOSIT_ROOT}:v:{int(record_id)}"))


register_cancel_code(CANCEL_CODE, CancelEntry(reopen=_reopen))
