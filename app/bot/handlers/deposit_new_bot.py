"""«بررسی و ثبت واریز» in the bot: a receipt photo or text, the verdict, and writing a hand sale's deposit down.

The draft lives in the person's chat state; photos are reduced to their marks at once and never stored.
Every step checks ``deposits`` again; registering a used deposit needs ``deposit_override`` and a reason.

Selling an account from the draft is ``deposit_sale_bot``; here the deposit is only written down.

Callback data: ``dep:n`` new draft, ``dep:a`` one more photo or text, ``dep:f`` the draft, ``dep:e:<field>`` type a
field, ``dep:k:<S|O>`` ask what was sold, ``dep:S:<purpose>`` register, ``dep:O:<purpose>`` register although used.
"""

from __future__ import annotations

import html
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.deposit_common import (
    Rows,
    actor_of,
    button,
    DRAFT,
    day,
    deposit_actor,
    markup_of,
    match_buttons,
    match_lines,
    may,
    money,
    sale_buttons,
    show,
    staff_actor,
)
from app.bot.deposit_draft import DepositDraft, drop_draft, load_draft, save_draft
from app.bot.deposit_entries import DEPOSIT_LIST_CALLBACK, DEPOSIT_ROOT
from app.bot.feature_actor import FeatureActor
from app.bot.handlers.action_reason import ask_reason, take_reason
from app.bot.handlers.deposit_bot import render_record
from app.bot.nav_input import CancelEntry, QuickAnswer, ask_text, finish_text_step, register_cancel_code
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services import deposit_ledger as ledger
from app.services.db_safe import rollback_quiet
from app.services.deposit_matching import find_matches
from app.services.deposit_text import (
    paid_on_text,
    parse_amount,
    parse_card_last4,
    parse_paid_on,
    parse_tracking,
    read_deposit_text,
    today,
)
from app.services.formatting import format_message, info_block, kv_line
from app.services.numbers import to_fa_digits
from app.services.receipt_fingerprints import download_receipt_marks
from app.services.shop_manual_adjust import parse_reason

router = Router(name="deposit_new_bot")

CANCEL_CODE = "dep_new"
FIELD_KEY = "dep_field"
FORM_CALLBACK = f"{DEPOSIT_ROOT}:f"
CLEAR = "پاک کردن"
ASK_RECEIPT = "🛍 <b>فروش دستی و بررسی رسید</b>\n\nعکس رسید یا متن رسید و پیامک بانک را بفرستید. عکس نگه داشته نمی‌شود؛ فقط نشانه‌هایش ذخیره می‌شود."
NOTHING_READ = "از این متن مبلغ، شمارهٔ پیگیری یا تاریخی خوانده نشد. متن کامل رسید یا عکس آن را بفرستید."
PHOTO_UNREADABLE = "عکس خوانده نشد. دوباره بفرستید یا مشخصات را دستی وارد کنید."


class DepositInput(StatesGroup):
    receipt = State()
    value = State()


@dataclass(frozen=True, slots=True)
class Field:
    label: str
    prompt: str
    parse: Callable[[str], Any]
    is_evidence: bool = True


def _label_text(limit: int) -> Callable[[str], str]:
    def parse(raw: str) -> str:
        text = " ".join(raw.split())
        if len(text) > limit:
            raise ledger.DepositError(f"حداکثر {to_fa_digits(limit)} نویسه بفرستید")
        return text

    return parse


FIELDS: dict[str, Field] = {
    "amount": Field("مبلغ", "مبلغ واریز را به تومان بفرستید.", parse_amount),
    "tracking_number": Field("شمارهٔ پیگیری", "شمارهٔ پیگیری یا ارجاع رسید را بفرستید.", parse_tracking),
    "paid_on": Field("تاریخ واریز", "تاریخ واریز را بفرستید؛ مثل ۱۴۰۵/۰۹/۲۵.", parse_paid_on),
    "card_last4": Field("کارت شما", "۴ رقم آخر کارتی را که پول به آن واریز شده بفرستید.", parse_card_last4),
    "customer_label": Field("مشتری", "نام یا آیدی مشتری را بفرستید.", _label_text(120), is_evidence=False),
    "note": Field("یادداشت", "یادداشت این واریز را بفرستید.", _label_text(200), is_evidence=False),
}


def _value_of(draft: DepositDraft, name: str) -> Any:
    return getattr(draft.evidence if FIELDS[name].is_evidence else draft, name)


def _with_value(draft: DepositDraft, name: str, value: Any) -> DepositDraft:
    if FIELDS[name].is_evidence:
        return replace(draft, evidence=replace(draft.evidence, **{name: value}))
    return replace(draft, **{name: value})


def _quick(draft: DepositDraft, name: str) -> tuple[QuickAnswer, ...]:
    answers = []
    if name == "paid_on":
        answers += [QuickAnswer(label, paid_on_text(today() - timedelta(days=ago))) for ago, label in enumerate(("امروز", "دیروز"))]
    if _value_of(draft, name) and name != "amount":
        answers.append(QuickAnswer(CLEAR, CLEAR))
    return tuple(answers)


# ---- the draft's screen ----

def _draft_lines(draft: DepositDraft) -> str:
    known = draft.evidence
    return info_block([
        kv_line("💵", "مبلغ", money(known.amount)),
        kv_line("🔢", "شمارهٔ پیگیری", f"<code>{html.escape(known.tracking_number)}</code>" if known.tracking_number else "—"),
        kv_line("🗓", "تاریخ واریز", day(known.paid_on)),
        kv_line("💳", "کارت شما", to_fa_digits(known.card_last4) if known.card_last4 else "—"),
        kv_line("🖼", "عکس رسید", to_fa_digits(len(known.photos)) if known.photos else "—"),
        kv_line("👤", "مشتری", html.escape(draft.customer_label or "—")),
        kv_line("📝", "یادداشت", html.escape(draft.note or "—")),
    ])


def _next_step(draft: DepositDraft) -> str | None:
    """What is still needed before this deposit can be registered."""
    known = draft.evidence
    if not (known.tracking_number or known.photos):
        return "عکس رسید یا شمارهٔ پیگیری را اضافه کنید."
    return None if known.amount else "مبلغ را وارد کنید."


async def draft_view(session: AsyncSession, actor: FeatureActor, draft: DepositDraft) -> tuple[str, InlineKeyboardMarkup]:
    rules = await ledger.shop_rules(session, actor.shop_id)
    matches = await find_matches(session, actor.shop_id, draft.evidence, similar=rules.warns_similar, hints=True)
    is_used = any(match.is_certain for match in matches)
    missing = _next_step(draft)
    if is_used:
        verdict = f"⛔ <b>این واریز قبلاً مصرف شده است؛ سرویس ندهید.</b>\n{match_lines(matches)}"
    elif matches:
        verdict = f"⚠️ <b>با دقت بررسی کنید؛ یکی بودن قطعی نیست.</b>\n{match_lines(matches)}"
    elif missing:
        verdict = f"ℹ️ {missing}"
    else:
        verdict = "✅ در واریزهای مصرف‌شده پیدا نشد. واریز شدن پول را در حساب خودتان ببینید."
    rows: Rows = []
    if (draft.evidence.tracking_number or draft.evidence.photos) and not is_used:
        # The amount may still be missing: the plan's price is offered on the next screens.
        rows.append(sale_buttons(DRAFT))
    if missing is None and not is_used:
        rows.append([button("📝 فقط ثبت واریز، بدون ساخت اکانت", f"{DEPOSIT_ROOT}:k:S")])
    names = list(FIELDS)
    rows += [
        [button(f"✏️ {FIELDS[name].label}", f"{DEPOSIT_ROOT}:e:{name}") for name in names[start:start + 2]]
        for start in range(0, len(names), 2)
    ]
    rows.append([button("➕ عکس یا متن رسید", f"{DEPOSIT_ROOT}:a")])
    rows += match_buttons(matches)
    if missing is None and is_used and may(actor, ledger.OVERRIDE_PERMISSION):
        rows.append([button("⚠️ ثبت با وجود تکراری بودن", f"{DEPOSIT_ROOT}:k:O")])
    text = format_message("🛍 فروش دستی", f"{_draft_lines(draft)}\n\n{verdict}")
    return text, markup_of(rows, DEPOSIT_LIST_CALLBACK)


async def _show_draft(callback: CallbackQuery, session: AsyncSession, actor: FeatureActor, draft: DepositDraft) -> None:
    text, markup = await draft_view(session, actor, draft)
    await show(callback, text, markup.inline_keyboard[:-1], DEPOSIT_LIST_CALLBACK)


# ---- taps ----

async def _ask_receipt(callback: CallbackQuery, state: FSMContext, return_to: str) -> None:
    await callback.answer()
    await ask_text(
        callback, state, prompt=ASK_RECEIPT, cancel_code=CANCEL_CODE, fsm_state=DepositInput.receipt, edit=True,
        return_to=return_to, extra_inline=InlineKeyboardMarkup(inline_keyboard=[[button("⌨️ ورود دستی", FORM_CALLBACK)]]),
    )


async def _ask_field(callback: CallbackQuery, state: FSMContext, draft: DepositDraft, name: str) -> None:
    await callback.answer()
    await state.update_data({FIELD_KEY: name})
    await ask_text(
        callback, state, prompt=f"✏️ {FIELDS[name].prompt}", cancel_code=CANCEL_CODE, fsm_state=DepositInput.value, edit=True,
        return_to=FORM_CALLBACK, quick=_quick(draft, name),
    )


@router.callback_query(F.data.regexp(rf"^{DEPOSIT_ROOT}:(?:[naf]|e:[a-z0-9_]{{1,20}})$"))
async def edit_draft(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await deposit_actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    _root, step, *rest = callback.data.split(":")
    if step == "n":
        await drop_draft(state)
        await _ask_receipt(callback, state, DEPOSIT_LIST_CALLBACK)
        return
    if step == "a":
        await _ask_receipt(callback, state, FORM_CALLBACK)
        return
    draft = await load_draft(state, actor.shop_id)
    if step == "e":
        if rest[0] not in FIELDS:
            await callback.answer(feedback.INVALID, show_alert=True)
            return
        await _ask_field(callback, state, draft, rest[0])
        return
    # A tap here leaves any prompt that was open.
    await state.set_state(None)
    await save_draft(state, draft)
    await callback.answer()
    await _show_draft(callback, session, actor, draft)


@router.callback_query(F.data.regexp(rf"^{DEPOSIT_ROOT}:k:[SO]$"))
async def ask_purpose(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await deposit_actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    await callback.answer()
    step = callback.data.rsplit(":", 1)[1]
    rows: Rows = [[button(label, f"{DEPOSIT_ROOT}:{step}:{key}") for key, label in ledger.PURPOSES.items()]]
    text = format_message("📝 ثبت واریز", "این پول بابت چه بود؟ سرویس را خودتان بیرون از اینجا داده‌اید یا می‌دهید.")
    await show(callback, text, rows, FORM_CALLBACK)


@router.callback_query(F.data.regexp(rf"^{DEPOSIT_ROOT}:[SO]:(?:{'|'.join(ledger.PURPOSES)})$"))
async def register(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await deposit_actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    _root, step, purpose = callback.data.split(":")
    draft = replace(await load_draft(state, actor.shop_id), purpose=purpose)
    reuse = None
    if step == "O":
        if not may(actor, ledger.OVERRIDE_PERMISSION):
            await callback.answer(feedback.NO_ACCESS, show_alert=True)
            return
        reason = await take_reason(state, callback)
        if reason is None:
            await ask_reason(callback, state, label="علت پذیرفتن واریز تکراری")
            return
        reuse = ledger.DepositReuse(note=parse_reason(reason), by=staff_actor(actor))
    try:
        record = await ledger.register_deposit(
            session, actor.shop_id, draft.deposit(), actor=staff_actor(actor), request_key=draft.request_key, reuse=reuse
        )
        record_id = int(record.id)
        await session.commit()
    except ValueError as exc:
        await rollback_quiet(session)
        await callback.answer(str(exc)[:190], show_alert=True)
        # Someone may have used the deposit since the screen was drawn; show what is true now.
        await _show_draft(callback, session, actor, draft)
        return
    await drop_draft(state)
    await render_record(callback, session, actor, record_id)
    await callback.answer("واریز ثبت شد ✅", show_alert=True)


# ---- typed and sent answers ----

async def _answer_draft(message: Message, session: AsyncSession, state: FSMContext, actor: FeatureActor, draft: DepositDraft) -> None:
    await state.set_state(None)
    await save_draft(state, draft)
    text, markup = await draft_view(session, actor, draft)
    await finish_text_step(message, state, text=text, inline=markup)


def _picture_id(message: Message) -> tuple[str, str] | None:
    """The sent picture's file id and unique id; a picture sent as a file counts too."""
    if message.photo:
        return message.photo[-1].file_id, message.photo[-1].file_unique_id
    document = message.document
    if document is not None and (document.mime_type or "").startswith("image/"):
        return document.file_id, document.file_unique_id
    return None


@router.message(DepositInput.receipt, F.photo | F.document | F.text)
async def receipt_sent(
    message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await actor_of(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        await state.set_state(None)
        await message.answer(feedback.NO_ACCESS)
        return
    draft = await load_draft(state, actor.shop_id)
    picture = _picture_id(message)
    if picture is not None:
        marks = await download_receipt_marks(message.bot, picture[0])
        if marks.sha256 is None:
            await message.answer(PHOTO_UNREADABLE)
            return
        draft = draft.with_photo(replace(marks, file_unique_id=picture[1]))
    facts = read_deposit_text(message.text or message.caption or "")
    if picture is None and facts.is_empty:
        await message.answer(NOTHING_READ)
        return
    await _answer_draft(message, session, state, actor, draft.with_facts(facts))


@router.message(DepositInput.value, F.text)
async def value_typed(
    message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await actor_of(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    name = (await state.get_data()).get(FIELD_KEY)
    if actor is None or name not in FIELDS:
        await state.set_state(None)
        await message.answer(feedback.NO_ACCESS if actor is None else feedback.INVALID)
        return
    draft = await load_draft(state, actor.shop_id)
    typed = (message.text or "").strip()
    try:
        value = None if typed == CLEAR and name != "amount" else FIELDS[name].parse(typed)
    except ValueError as exc:
        # The prompt stays open so a corrected value can be sent.
        await message.answer(html.escape(str(exc)))
        return
    await _answer_draft(message, session, state, actor, _with_value(draft, name, value))


async def _reopen(message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext, **kw: Any) -> None:
    """Only when the screen a prompt came from cannot be replayed: the draft again."""
    actor = await actor_of(
        session, db_user, is_reseller_bot=bool(kw.get("is_reseller_bot")), reseller_owner_id=kw.get("reseller_owner_id")
    )
    if actor is not None:
        text, markup = await draft_view(session, actor, await load_draft(state, actor.shop_id))
        await message.answer(text, reply_markup=markup)


register_cancel_code(CANCEL_CODE, CancelEntry(reopen=_reopen))
