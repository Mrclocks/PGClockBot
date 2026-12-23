"""«فروش دستی» in the bot: from a checked receipt to a new or renewed account and its link, in a few taps.

Needs ``deposits`` and the panel rights of the customer screens, checked again on each tap. The sale starts from the
open draft or from a deposit that is already written down. Rules live in ``app.services.hand_sale``.

Callback data (``0`` stands for the draft, or for a new account): ``dep:x:<record>`` ask which account to renew,
``dep:z:<record>:<account>`` pick the plan, ``dep:q:<record>:<account>:<plan>`` confirm,
``dep:Q:<record>:<account>:<plan>:<amount>`` sell, ``dep:K:<record>`` look an unknown outcome up in the panel,
``dep:w:<record>`` send the link and QR.
"""

from __future__ import annotations

import html
from dataclasses import dataclass, replace
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.deposit_common import (
    DRAFT,
    ID,
    NEW_ACCOUNT,
    Rows,
    actor_of,
    button,
    markup_of,
    match_lines,
    money,
    show,
    staff_actor,
)
from app.bot.deposit_draft import DepositDraft, drop_draft, load_draft
from app.bot.deposit_entries import DEPOSIT_ROOT
from app.bot.feature_actor import FeatureActor
from app.bot.handlers.deposit_bot import render_record
from app.bot.handlers.deposit_delivery_bot import delivery_actor
from app.bot.handlers.deposit_new_bot import FORM_CALLBACK
from app.bot.nav_input import CancelEntry, ask_text, finish_text_step, register_cancel_code
from app.db.models import BotUser, DepositRecord, Plan
from app.services import bot_feedback_texts as feedback
from app.services import deposit_ledger as ledger
from app.services import deposit_delivery as delivery
from app.services import hand_sale
from app.services.db_safe import rollback_quiet
from app.services.delivery import send_subscription_qr_photo
from app.services.deposit_matching import DepositMatch, find_matches
from app.services.formatting import format_message, info_block, kv_line
from app.services.hand_sale import AccountSale
from app.services.numbers import to_fa_digits
from app.services.panel_accounts import PanelAccount, account_by_id, find_account, read_lookup
from app.services.users import get_all_settings

router = Router(name="deposit_sale_bot")

CANCEL_CODE = "dep_sale"
RECORD_KEY = "dep_sale_record"
# The largest amount whose confirm button still fits Telegram's 64 bytes.
AMOUNT = r"\d{1,14}"
ASK_ACCOUNT = "🔄 نام کاربری یا لینک اشتراک اکانتی را که تمدید می‌شود بفرستید.\n\nلازم نیست مشتری عضو ربات باشد."
DRAFT_GONE = "این فروش قبلاً انجام شده یا رسیدش پاک شده است. از «فروش دستی» دوباره شروع کنید."
NO_PLANS = "پلن فعالی برای فروش نیست. اول در «فروش و پلن‌ها» پلن بسازید."
LINK_UNREADABLE = "لینک اکانت از پنل خوانده نشد. کمی بعد «لینک و QR اکانت» را بزنید."


class DepositSaleInput(StatesGroup):
    account = State()


@dataclass(frozen=True, slots=True)
class Step:
    """The numbers one button carries."""

    record_id: int
    account_id: int = NEW_ACCOUNT
    plan_id: int = 0
    amount: int = 0

    @property
    def back(self) -> str:
        return FORM_CALLBACK if self.record_id == DRAFT else f"{DEPOSIT_ROOT}:v:{self.record_id}"

    @property
    def sale(self) -> AccountSale:
        return AccountSale(self.plan_id, None if self.account_id == NEW_ACCOUNT else self.account_id)


def _step(callback: CallbackQuery) -> Step:
    return Step(*(int(part) for part in callback.data.split(":")[2:]))


async def _alert(callback: CallbackQuery, session: AsyncSession, exc: ValueError) -> None:
    await rollback_quiet(session)
    await callback.answer(str(exc)[:190], show_alert=True)


async def _open_record(session: AsyncSession, actor: FeatureActor, step: Step) -> DepositRecord | None:
    """The written-down deposit to sell from, or None for the draft."""
    if step.record_id == DRAFT:
        return None
    record = await ledger.get_record(session, actor.shop_id, step.record_id)
    if not delivery.is_deliverable(record):
        raise ledger.DepositError(delivery.ALREADY_STARTED)
    return record


async def _open_draft(state: FSMContext, actor: FeatureActor) -> DepositDraft:
    draft = await load_draft(state, actor.shop_id)
    if not (draft.evidence.tracking_number or draft.evidence.photos):
        raise ledger.DepositError(DRAFT_GONE)
    return draft


# ---- which account ----

@router.callback_query(F.data.regexp(rf"^{DEPOSIT_ROOT}:x:{ID}$"))
async def ask_account(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await delivery_actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    step = _step(callback)
    try:
        if not hand_sale.may_sell(actor.staff, hand_sale.RENEW):
            raise ledger.DepositError(delivery.DENIED)
        await _open_record(session, actor, step)
    except ValueError as exc:
        await _alert(callback, session, exc)
        return
    await callback.answer()
    await state.update_data({RECORD_KEY: step.record_id})
    await ask_text(
        callback, state, prompt=ASK_ACCOUNT, cancel_code=CANCEL_CODE, fsm_state=DepositSaleInput.account, edit=True,
        return_to=step.back,
    )


def _account_lines(account: PanelAccount) -> str:
    lines = [
        kv_line("🔐", "اکانت", f"<code>{html.escape(account.username)}</code>"),
        kv_line("🔖", "وضعیت", html.escape(account.status)),
        kv_line("📊", "مصرف", html.escape(to_fa_digits(account.usage))),
        kv_line("📅", "پایان", html.escape(to_fa_digits(account.expire))),
    ]
    if account.service is not None:
        lines.append("👤 این اکانت در ربات هم به یک مشتری وصل است؛ تمدید به او خبر داده می‌شود.")
    return info_block(lines)


@router.message(DepositSaleInput.account, F.text)
async def account_typed(
    message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await actor_of(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    record_id = (await state.get_data()).get(RECORD_KEY)
    if actor is None or record_id is None:
        await state.set_state(None)
        await message.answer(feedback.NO_ACCESS if actor is None else feedback.INVALID)
        return
    try:
        account = await find_account(session, actor.shop_id, read_lookup(message.text))
    except ValueError as exc:
        # The prompt stays open so a corrected name or link can be sent.
        await rollback_quiet(session)
        await message.answer(html.escape(str(exc)))
        return
    await state.set_state(None)
    step = Step(int(record_id))
    rows: Rows = [
        [button("✅ همین است؛ انتخاب پلن", f"{DEPOSIT_ROOT}:z:{step.record_id}:{account.user_id}")],
        [button("🔎 اکانت دیگر", f"{DEPOSIT_ROOT}:x:{step.record_id}")],
    ]
    text = format_message("🔄 تمدید اکانت", _account_lines(account))
    await finish_text_step(message, state, text=text, inline=markup_of(rows, step.back))


# ---- which plan ----

@router.callback_query(F.data.regexp(rf"^{DEPOSIT_ROOT}:z:{ID}:{ID}$"))
async def pick_plan(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await delivery_actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    step = _step(callback)
    try:
        if not hand_sale.may_sell(actor.staff, step.sale.purpose):
            raise ledger.DepositError(delivery.DENIED)
        if await _open_record(session, actor, step) is None:
            await _open_draft(state, actor)
        plans = await hand_sale.sale_plans(session, actor.staff)
        if not plans:
            raise ledger.DepositError(NO_PLANS)
    except ValueError as exc:
        await _alert(callback, session, exc)
        return
    await callback.answer()
    rows: Rows = [
        [button(f"{plan.name} · {money(plan.price)}", f"{DEPOSIT_ROOT}:q:{step.record_id}:{step.account_id}:{plan.id}")]
        for plan in plans
    ]
    title = "➕ اکانت تازه" if step.account_id == NEW_ACCOUNT else "🔄 تمدید اکانت"
    await show(callback, format_message(title, "کدام پلن؟"), rows, step.back)


# ---- confirm and sell ----

def _confirm_text(plan: Plan, account: PanelAccount | None, amount: int, matches: list[DepositMatch]) -> str:
    lines = [
        kv_line("📦", "پلن", html.escape(plan.name)),
        kv_line("💵", "مبلغ واریز", money(amount)),
    ]
    if account is None:
        body, action = info_block(lines), "یک اکانت تازه در پنل ساخته می‌شود و لینکش همین‌جا می‌آید."
    else:
        body = f"{_account_lines(account)}\n\n{info_block(lines)}"
        action = "مصرف صفر می‌شود و حجم و مدت پلن از همین حالا شروع می‌شود."
    if amount and amount != plan.price:
        action += f"\n⚠️ مبلغ با قیمت پلن ({money(plan.price)}) فرق دارد."
    if matches:
        action += f"\n\n⚠️ <b>با دقت بررسی کنید:</b>\n{match_lines(matches)}"
    return f"{body}\n\n{action}\n\nرسید و واریز شدن پول را دیده‌اید؟"


async def _amount_and_matches(
    session: AsyncSession, state: FSMContext, actor: FeatureActor, step: Step, plan: Plan
) -> tuple[int, list[DepositMatch]]:
    """The amount this sale writes down (the plan's price while none was given) and where it was seen before."""
    record = await _open_record(session, actor, step)
    if record is not None:
        return int(record.amount), []
    draft = await _open_draft(state, actor)
    amount = int(draft.evidence.amount or plan.price or 0)
    rules = await ledger.shop_rules(session, actor.shop_id)
    evidence = replace(draft.evidence, amount=amount or None)
    matches = await find_matches(session, actor.shop_id, evidence, similar=rules.warns_similar)
    certain = [match for match in matches if match.is_certain]
    if certain:
        raise ledger.DepositAlreadyUsed(certain)
    return amount, matches


@router.callback_query(F.data.regexp(rf"^{DEPOSIT_ROOT}:q:{ID}:{ID}:{ID}$"))
async def confirm(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await delivery_actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    step = _step(callback)
    try:
        plan = await delivery.requested_plan(session, actor.staff, step.plan_id)
        amount, matches = await _amount_and_matches(session, state, actor, step, plan)
        is_renewal = step.account_id != NEW_ACCOUNT
        account = await account_by_id(session, actor.shop_id, step.account_id) if is_renewal else None
    except ValueError as exc:
        await _alert(callback, session, exc)
        return
    await callback.answer()
    label = "✅ ثبت و تمدید" if is_renewal else "✅ ثبت و ساخت اکانت"
    numbers = f"{step.record_id}:{step.account_id}:{step.plan_id}"
    rows: Rows = [[button(label, f"{DEPOSIT_ROOT}:Q:{numbers}:{amount}")]] if amount else []
    if step.record_id == DRAFT:
        rows.append([button("✏️ مبلغ واریز چیز دیگری است", f"{DEPOSIT_ROOT}:e:amount")])
    text = format_message("🛍 فروش دستی", _confirm_text(plan, account, amount, matches))
    await show(callback, text, rows, f"{DEPOSIT_ROOT}:z:{step.record_id}:{step.account_id}")


async def _run(session: AsyncSession, state: FSMContext, actor: FeatureActor, step: Step) -> hand_sale.SaleResult:
    who = staff_actor(actor)
    if step.record_id != DRAFT:
        await hand_sale.deliver_sale(session, actor.staff, actor.shop_id, step.record_id, step.sale, actor=who)
        return hand_sale.SaleResult(step.record_id, is_new=True)
    draft = await _open_draft(state, actor)
    # The amount on the button is the one the person saw and accepted.
    deposit = replace(draft, evidence=replace(draft.evidence, amount=step.amount)).deposit()
    return await hand_sale.sell(
        session, actor.staff, actor.shop_id, deposit, step.sale, actor=who, request_key=draft.request_key
    )


@router.callback_query(F.data.regexp(rf"^{DEPOSIT_ROOT}:Q:{ID}:{ID}:{ID}:{AMOUNT}$"))
async def sell(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await delivery_actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    step = _step(callback)
    if step.record_id == DRAFT:
        try:
            await _open_draft(state, actor)
        except ledger.DepositError as exc:
            await _alert(callback, session, exc)
            return
    await callback.answer("در حال انجام…")
    try:
        result = await _run(session, state, actor, step)
    except ValueError as exc:
        await rollback_quiet(session)
        record_id = step.record_id
        if isinstance(exc, hand_sale.SaleNotDelivered):
            # The deposit is written down; the sale goes on from its record.
            record_id = exc.record_id
            await drop_draft(state)
        back = Step(int(record_id)).back
        await show(callback, f"❌ {html.escape(str(exc))}", [[button("🧾 دیدن واریز و ادامه", back)]] if record_id else [], back)
        return
    if step.record_id == DRAFT:
        await drop_draft(state)
    await render_record(callback, session, actor, result.record_id)
    if result.is_new:
        await _send_link(callback, session, actor, result.record_id)


# ---- afterwards ----

async def _send_link(callback: CallbackQuery, session: AsyncSession, actor: FeatureActor, record_id: int) -> None:
    """The account's QR and link as a separate message the seller forwards to the customer."""
    if callback.message is None:
        return
    record = await ledger.get_record(session, actor.shop_id, record_id)
    name = record.panel_username
    ui = await get_all_settings(session, reseller_id=actor.shop_id)
    try:
        link = await hand_sale.sale_link(session, actor.staff, actor.shop_id, record)
    except ValueError:
        link = None
    if not link:
        await callback.message.answer(LINK_UNREADABLE)
    elif not await send_subscription_qr_photo(callback.bot, callback.message.chat.id, link, ui, username=name):
        await callback.message.answer(f"🔐 <code>{html.escape(name or '')}</code>\n\n<code>{html.escape(link)}</code>")


@router.callback_query(F.data.regexp(rf"^{DEPOSIT_ROOT}:[wK]:{ID}$"))
async def link_or_check(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await delivery_actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    record_id = _step(callback).record_id
    is_check = callback.data.startswith(f"{DEPOSIT_ROOT}:K:")
    try:
        await ledger.get_record(session, actor.shop_id, record_id)
        is_delivered = not is_check or await hand_sale.check_sale(
            session, actor.staff, actor.shop_id, record_id, actor=staff_actor(actor)
        )
    except ValueError as exc:
        await _alert(callback, session, exc)
        return
    if is_check:
        note = "اکانت در پنل هست؛ تحویل ثبت شد ✅" if is_delivered else "در پنل انجام نشده بود. حالا می‌توانید دوباره تحویل بدهید."
        await callback.answer(note, show_alert=True)
        await render_record(callback, session, actor, record_id)
    else:
        await callback.answer()
    if is_delivered:
        await _send_link(callback, session, actor, record_id)


async def _reopen(message: Message, _session: AsyncSession, _db_user: BotUser, state: FSMContext, **_kw: Any) -> None:
    """Only when the screen a prompt came from cannot be replayed: a button back to it."""
    step = Step(int((await state.get_data()).get(RECORD_KEY) or DRAFT))
    await message.answer("تمدید لغو شد.", reply_markup=markup_of([], step.back))


register_cancel_code(CANCEL_CODE, CancelEntry(reopen=_reopen))
