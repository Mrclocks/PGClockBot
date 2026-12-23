"""«بررسی واریز» of one waiting receipt in the bot: where the deposit was used, its number, and the approval.

Opens when an approval is refused because of its deposit. Everything needs ``payments`` in the payment's own shop;
accepting a used deposit also needs ``deposit_override`` and a reason. Rules live in ``app.services.deposit_review``.

Callback data: ``dep:p:<payment>`` the screen, ``dep:t:<payment>`` type its tracking number,
``dep:A:<payment>`` approve, ``dep:P:<payment>`` approve although the deposit was used.
"""

from __future__ import annotations

import html
import logging
from dataclasses import replace
from typing import Any

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.deposit_common import (
    ID,
    Rows,
    actor_of,
    button,
    day,
    deposit_actor,
    markup_of,
    match_buttons,
    match_lines,
    may,
    money,
    staff_actor,
)
from app.bot.deposit_entries import DEPOSIT_ROOT
from app.bot.feature_actor import FeatureActor
from app.bot.handlers.action_reason import ask_reason, take_reason
from app.bot.nav_input import CancelEntry, ask_text, finish_text_step, register_cancel_code
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, Payment
from app.services import bot_feedback_texts as feedback
from app.services import deposit_ledger as ledger
from app.services.db_safe import rollback_quiet
from app.services.deposit_review import NOT_WAITING, DepositReview, allow_reuse, load_review, save_facts
from app.services.deposit_text import parse_tracking
from app.services.formatting import format_message, info_block, kv_line
from app.services.numbers import to_fa_digits
from app.services.payment_review_actions import execute_payment_approve

logger = logging.getLogger(__name__)
router = Router(name="deposit_review_bot")

PERMISSION = "payments"
CANCEL_CODE = "dep_review"
PAYMENT_KEY = "dep_payment"


class DepositReviewInput(StatesGroup):
    tracking = State()


def _verdict(review: DepositReview) -> str:
    if not review.is_waiting:
        return NOT_WAITING
    if review.is_used:
        return f"⛔ <b>این واریز قبلاً مصرف شده است.</b>\n{match_lines(review.matches)}"
    if review.needs_tracking:
        return "🔢 برای تأیید، اول شمارهٔ پیگیری رسید را ثبت کنید."
    if review.matches:
        return f"⚠️ <b>با دقت بررسی کنید؛ یکی بودن قطعی نیست.</b>\n{match_lines(review.matches)}"
    return "✅ در واریزهای مصرف‌شده پیدا نشد."


def review_view(actor: FeatureActor, review: DepositReview) -> tuple[str, InlineKeyboardMarkup]:
    payment_id, known = int(review.payment.id), review.evidence
    text = info_block([
        kv_line("💵", "مبلغ", money(known.amount)),
        kv_line("🔢", "شمارهٔ پیگیری", f"<code>{html.escape(known.tracking_number)}</code>" if known.tracking_number else "—"),
        kv_line("🗓", "تاریخ واریز", day(known.paid_on)),
    ])
    rows: Rows = []
    if review.is_waiting:
        if not review.is_used and not review.needs_tracking:
            rows.append([button("✅ تأیید", f"{DEPOSIT_ROOT}:A:{payment_id}")])
        rows.append([button("🔢 ثبت شمارهٔ پیگیری", f"{DEPOSIT_ROOT}:t:{payment_id}")])
        if review.is_used and not review.needs_tracking and may(actor, ledger.OVERRIDE_PERMISSION):
            rows.append([button("⚠️ تأیید با وجود تکراری بودن", f"{DEPOSIT_ROOT}:P:{payment_id}")])
        rows.append([button("❌ رد", f"payrev:no:{payment_id}")])
    if may(actor, ledger.PERMISSION):
        rows += match_buttons(review.matches)
    back = "adm:payments" if actor.shop_id is None else "res:payments"
    title = f"🧾 بررسی واریز پرداخت {to_fa_digits(payment_id)}"
    warnings = "".join(f"\n⚠️ {html.escape(line)}" for line in review.text_warnings)
    return format_message(title, f"{text}\n\n{_verdict(review)}{warnings}"), markup_of(rows, back)


async def send_review(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, payment_id: int, *,
    is_reseller_bot: bool, reseller_owner_id: int | None,
) -> None:
    """After a refused approval: the deposit's screen as a new message, so the review card keeps its photo."""
    actor = await actor_of(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id, permission=PERMISSION
    )
    if actor is None or callback.message is None:
        return
    try:
        text, markup = review_view(actor, await load_review(session, actor.shop_id, payment_id))
    except ledger.DepositError:
        logger.debug("no deposit review for payment=%s", payment_id, exc_info=True)
        return
    await callback.message.answer(text, reply_markup=markup)


async def send_order_review(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, order_id: int) -> None:
    """The same for an approval started from a platform order."""
    payment_id = await session.scalar(
        select(Payment.id).where(Payment.order_id == int(order_id)).order_by(Payment.id.desc()).limit(1)
    )
    if payment_id:
        await send_review(callback, session, db_user, int(payment_id), is_reseller_bot=False, reseller_owner_id=None)


@router.callback_query(F.data.regexp(rf"^{DEPOSIT_ROOT}:[pt]:{ID}$"))
async def open_review(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await deposit_actor(
        callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id, permission=PERMISSION
    )
    if actor is None:
        return
    _root, step, raw_id = callback.data.split(":")
    try:
        review = await load_review(session, actor.shop_id, int(raw_id))
    except ledger.DepositError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    if step == "t" and not review.is_waiting:
        await callback.answer(NOT_WAITING, show_alert=True)
        return
    await callback.answer()
    if step == "t":
        await state.update_data({PAYMENT_KEY: int(raw_id)})
        await ask_text(
            callback, state, prompt="🔢 شمارهٔ پیگیری یا ارجاع رسید را بفرستید.", cancel_code=CANCEL_CODE,
            fsm_state=DepositReviewInput.tracking, edit=True, return_to=f"{DEPOSIT_ROOT}:p:{raw_id}",
        )
        return
    text, markup = review_view(actor, review)
    if callback.message:
        await safe_edit_text(callback.message, text, reply_markup=markup)


@router.message(DepositReviewInput.tracking, F.text)
async def tracking_typed(
    message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await actor_of(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id, permission=PERMISSION
    )
    payment_id = (await state.get_data()).get(PAYMENT_KEY)
    if actor is None or not payment_id:
        await state.set_state(None)
        await message.answer(feedback.NO_ACCESS if actor is None else feedback.INVALID)
        return
    try:
        number = parse_tracking(message.text)
        review = await load_review(session, actor.shop_id, int(payment_id))
        facts = replace(review.evidence, tracking_number=number)
        await save_facts(session, actor.shop_id, int(payment_id), facts, actor=staff_actor(actor))
        await session.commit()
        review = await load_review(session, actor.shop_id, int(payment_id))
    except ValueError as exc:
        await rollback_quiet(session)
        await message.answer(html.escape(str(exc)))
        return
    await state.set_state(None)
    text, markup = review_view(actor, review)
    await finish_text_step(message, state, text=text, inline=markup)


@router.callback_query(F.data.regexp(rf"^{DEPOSIT_ROOT}:[AP]:{ID}$"))
async def approve(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await deposit_actor(
        callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id, permission=PERMISSION
    )
    if actor is None:
        return
    _root, step, raw_id = callback.data.split(":")
    payment_id, reuse = int(raw_id), None
    try:
        review = await load_review(session, actor.shop_id, payment_id)
        if step == "P":
            if not may(actor, ledger.OVERRIDE_PERMISSION):
                await callback.answer(feedback.NO_ACCESS, show_alert=True)
                return
            reason = await take_reason(state, callback)
            if reason is None:
                await ask_reason(callback, state, label="علت پذیرفتن واریز تکراری")
                return
            reuse = await allow_reuse(
                session, actor.staff, actor.shop_id, payment_id, reason=reason, actor=staff_actor(actor)
            )
    except ValueError as exc:
        await rollback_quiet(session)
        await callback.answer(str(exc), show_alert=True)
        return
    result = await execute_payment_approve(
        session, review.payment, reviewer_tg=int(db_user.telegram_id), bot=callback.bot, source="deposit_review", reuse=reuse
    )
    try:
        await callback.answer(result.alert_fa[:190], show_alert=True)
    except TelegramAPIError:
        # Delivering may outlast the tap; the screen below still shows the result.
        logger.warning("deposit review: late answer payment=%s", payment_id, exc_info=True)
    text, markup = review_view(actor, await load_review(session, actor.shop_id, payment_id))
    if callback.message:
        await safe_edit_text(callback.message, text, reply_markup=markup)


async def _reopen(message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: Any) -> None:
    """Only when the review screen cannot be replayed: draw it again."""
    actor = await actor_of(
        session, db_user, is_reseller_bot=bool(kw.get("is_reseller_bot")), reseller_owner_id=kw.get("reseller_owner_id"),
        permission=PERMISSION,
    )
    payment_id = (await state.get_data()).get(PAYMENT_KEY)
    if actor is not None and payment_id:
        text, markup = review_view(actor, await load_review(session, actor.shop_id, int(payment_id)))
        await message.answer(text, reply_markup=markup)


register_cancel_code(CANCEL_CODE, CancelEntry(reopen=_reopen))
