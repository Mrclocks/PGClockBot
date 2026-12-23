"""Short step-by-step forms in the bot: typed values and button choices, a summary, then one save.

A feature declares a ``Wizard``: its steps, who may use it (``authorize``) and what saving does
(``submit``, which raises ``ValueError`` with a Persian message for a rule the service refuses).
The actor is resolved again on every step and right before saving, so a permission taken away
mid-form stops the form. Each form carries a request key from ``secrets`` that the submit may
use to make a repeated «ثبت» tap idempotent. Callback data: ``wz:<wizard>:<c|ok|go>[:<choice>]``.
"""

from __future__ import annotations

import html
import logging
import secrets
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.nav_input import (
    CancelEntry,
    QuickAnswer,
    ask_text,
    delete_user_message,
    form_origin,
    register_cancel_code,
)
from app.bot.soft_callback import is_tap
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.bot_setting_values import parse_bounded_int
from app.services.numbers import to_fa_digits
from app.services.user_errors import domain_error_text

logger = logging.getLogger(__name__)
router = Router(name="form_wizard")

ROOT = "wz"
CANCEL_CODE = "wz"
STATE_KEY = "wz_form"
REQUEST_KEY = "_request_key"
PICK_ONE = "یکی از گزینه‌ها را بزنید."
NOTHING_TO_PICK = "گزینه‌ای برای انتخاب نیست؛ «انصراف» را بزنید."
CONFIRM_LABEL = "✅ ثبت"


class WizardInput(StatesGroup):
    value = State()


@dataclass(frozen=True, slots=True)
class Choice:
    value: str
    label: str


ChoiceLoader = Callable[[AsyncSession, Any, dict[str, Any]], Awaitable[Sequence[Choice]]]


@dataclass(frozen=True, slots=True)
class Step:
    """One question: typed (``parse``) or picked from buttons (``choices`` or ``load_choices``)."""

    field: str
    label: str
    prompt: str
    parse: Callable[[str], Any] | None = None
    choices: tuple[Choice, ...] = ()
    load_choices: ChoiceLoader | None = None
    # Asked only when this returns True for the values so far.
    when: Callable[[dict[str, Any]], bool] | None = None
    # One-tap answers of a typed step (unlimited, no cap, automatic); each goes through ``parse``.
    quick: tuple[QuickAnswer, ...] = ()

    @property
    def is_choice(self) -> bool:
        return self.parse is None


@dataclass(frozen=True, slots=True)
class BotContext:
    db_user: BotUser
    is_reseller_bot: bool = False
    reseller_owner_id: int | None = None


@dataclass(frozen=True, slots=True)
class Wizard:
    key: str
    title: str
    steps: tuple[Step, ...]
    # The acting staff (an opaque value passed to ``submit``), or None when the person may not use the form.
    authorize: Callable[[AsyncSession, BotContext], Awaitable[Any]]
    # Saves the values; returns the text shown after saving.
    submit: Callable[[AsyncSession, Any, dict[str, Any]], Awaitable[str]]
    # The screen the form opens from, and returns to (callback data).
    back: Callable[[Any], str]
    intro: str = ""
    # More text for the first question, read when the form opens (what is free now); empty when unknown.
    load_intro: Callable[[AsyncSession, Any, dict[str, Any]], Awaitable[str]] | None = None
    labels: dict[str, Callable[[Any], str]] = field(default_factory=dict)


WIZARDS: dict[str, Wizard] = {}


def whole_number(label: str, low: int, high: int) -> Callable[[str], int]:
    """A parser of one whole number in ``[low, high]``; refuses decimals, NaN and exponents."""

    def parse(raw: str) -> int:
        try:
            return parse_bounded_int(raw, low, high)
        except ValueError:
            raise ValueError(f"«{label}» را یک عدد صحیح بین {to_fa_digits(low)} و {to_fa_digits(high)} بفرستید.") from None

    return parse


def register_wizard(wizard: Wizard) -> Wizard:
    if not wizard.key or ":" in wizard.key or len(wizard.key) > 8:
        raise ValueError(f"invalid wizard key: {wizard.key!r}")
    WIZARDS[wizard.key] = wizard
    return wizard


def start_callback(wizard: Wizard) -> str:
    return f"{ROOT}:{wizard.key}:go"



def _next_step(wizard: Wizard, values: dict[str, Any], start: int) -> int | None:
    for index in range(start, len(wizard.steps)):
        step = wizard.steps[index]
        if step.when is None or step.when(values):
            return index
    return None


async def _choices(session: AsyncSession, actor: Any, step: Step, values: dict[str, Any]) -> tuple[Choice, ...]:
    if step.load_choices is not None:
        return tuple(await step.load_choices(session, actor, values))
    return step.choices


def _picked_label_key(field_name: str) -> str:
    return f"_{field_name}_label"


def _value_label(wizard: Wizard, step: Step, values: dict[str, Any]) -> str:
    picked = values.get(_picked_label_key(step.field))
    if picked is not None:
        return str(picked)
    formatter = wizard.labels.get(step.field)
    value = values[step.field]
    return formatter(value) if formatter else str(value)


def summary_text(wizard: Wizard, values: dict[str, Any]) -> str:
    lines = [f"📝 <b>{html.escape(wizard.title)}</b>", ""]
    for step in wizard.steps:
        if step.field in values:
            shown = html.escape(_value_label(wizard, step, values))
            lines.append(f"{html.escape(step.label)}: <b>{shown}</b>")
    lines += ["", "اگر درست است «ثبت» را بزنید."]
    return "\n".join(lines)


def _confirm_markup(wizard: Wizard, actor: Any) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=CONFIRM_LABEL, callback_data=f"{ROOT}:{wizard.key}:ok")],
        [kb.back_button(None, wizard.back(actor))],
    ])


async def _intro(session: AsyncSession, wizard: Wizard, actor: Any, values: dict[str, Any]) -> str:
    loaded = await wizard.load_intro(session, actor, values) if wizard.load_intro else ""
    return "".join(f"{html.escape(part)}\n\n" for part in (wizard.intro, loaded) if part)


async def _ask(
    target: Message | CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    *,
    wizard: Wizard,
    actor: Any,
    values: dict[str, Any],
    index: int,
) -> None:
    step = wizard.steps[index]
    await state.update_data({STATE_KEY: {"key": wizard.key, "step": index, "values": values}})
    extra = None
    if step.is_choice:
        options = await _choices(session, actor, step, values)
        buttons = [
            InlineKeyboardButton(text=option.label[:64], callback_data=f"{ROOT}:{wizard.key}:c:{position}")
            for position, option in enumerate(options)
        ]
        extra = InlineKeyboardMarkup(inline_keyboard=kb.pack_long_list(buttons)) if buttons else None
    intro = await _intro(session, wizard, actor, values) if index == _next_step(wizard, {}, 0) else ""
    prompt = f"📝 <b>{html.escape(wizard.title)}</b>\n{intro}{html.escape(step.prompt)}"
    if step.is_choice and extra is None:
        prompt += f"\n\n{NOTHING_TO_PICK}"
    origin = await form_origin(state) or wizard.back(actor)
    await ask_text(
        target,
        state,
        prompt=prompt,
        cancel_code=CANCEL_CODE,
        fsm_state=WizardInput.value,
        extra_inline=extra,
        edit=is_tap(target),
        return_to=origin,
        quick=() if step.is_choice else step.quick,
    )


async def _advance(
    target: Message | CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    *,
    wizard: Wizard,
    actor: Any,
    values: dict[str, Any],
    after: int,
) -> None:
    following = _next_step(wizard, values, after)
    if following is not None:
        await _ask(target, state, session, wizard=wizard, actor=actor, values=values, index=following)
        return
    await state.set_state(None)
    await state.update_data({STATE_KEY: {"key": wizard.key, "step": len(wizard.steps), "values": values}})
    text, markup = summary_text(wizard, values), _confirm_markup(wizard, actor)
    if is_tap(target):
        if target.message:
            await safe_edit_text(target.message, text, reply_markup=markup)
        return
    await target.answer(text, reply_markup=markup)


async def start_wizard(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    *,
    wizard: Wizard,
    actor: Any,
    initial: dict[str, Any] | None = None,
) -> None:
    """Open the first question; ``initial`` presets values the steps can read (and ``when`` can skip)."""
    values = {**(initial or {}), REQUEST_KEY: secrets.token_hex(16)}
    await _advance(callback, state, session, wizard=wizard, actor=actor, values=values, after=0)


def _context(db_user: BotUser, is_reseller_bot: bool, reseller_owner_id: int | None) -> BotContext:
    return BotContext(db_user=db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)


async def _pending(state: FSMContext, key: str) -> dict[str, Any] | None:
    pending = (await state.get_data()).get(STATE_KEY) or {}
    return pending if pending.get("key") == key else None


async def _pick(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, wizard: Wizard, actor: Any, raw: str
) -> None:
    pending = await _pending(state, wizard.key)
    index = int(pending["step"]) if pending else len(wizard.steps)
    if pending is None or index >= len(wizard.steps) or not wizard.steps[index].is_choice:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    step = wizard.steps[index]
    values = dict(pending.get("values") or {})
    options = await _choices(session, actor, step, values)
    position = int(raw) if raw.isdigit() else -1
    if not 0 <= position < len(options):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    values[step.field] = options[position].value
    values[_picked_label_key(step.field)] = options[position].label
    await callback.answer()
    await _advance(callback, state, session, wizard=wizard, actor=actor, values=values, after=index + 1)


async def _confirm(callback: CallbackQuery, state: FSMContext, session: AsyncSession, wizard: Wizard, actor: Any) -> None:
    pending = await _pending(state, wizard.key)
    if pending is None or int(pending.get("step") or 0) < len(wizard.steps):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    try:
        done = await wizard.submit(session, actor, dict(pending.get("values") or {}))
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    await state.update_data({STATE_KEY: None})
    await callback.answer(feedback.SAVED)
    if callback.message:
        markup = InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(None, wizard.back(actor))]])
        await safe_edit_text(callback.message, f"{feedback.SAVED_WITH_ICON}\n{done}", reply_markup=markup)


@router.callback_query(F.data.startswith(f"{ROOT}:"))
async def wizard_callback(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    parts = (callback.data or "").split(":")
    wizard = WIZARDS.get(parts[1]) if len(parts) >= 3 else None
    if wizard is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    actor = await wizard.authorize(session, _context(db_user, is_reseller_bot, reseller_owner_id))
    if actor is None:
        await state.update_data({STATE_KEY: None})
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    action = parts[2]
    if action == "go":
        await callback.answer()
        await start_wizard(callback, state, session, wizard=wizard, actor=actor)
    elif action == "c" and len(parts) == 4:
        await _pick(callback, state, session, wizard, actor, parts[3])
    elif action == "ok":
        await _confirm(callback, state, session, wizard, actor)
    else:
        await callback.answer(feedback.INVALID, show_alert=True)


@router.message(WizardInput.value)
async def wizard_input(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    pending = (await state.get_data()).get(STATE_KEY) or {}
    wizard = WIZARDS.get(str(pending.get("key") or ""))
    text = (message.text or "").strip()
    if wizard is None or kb.is_cancel_text(text):
        await state.set_state(None)
        await state.update_data({STATE_KEY: None})
        await delete_user_message(message)
        return
    actor = await wizard.authorize(session, _context(db_user, is_reseller_bot, reseller_owner_id))
    if actor is None:
        await state.set_state(None)
        await state.update_data({STATE_KEY: None})
        await message.answer(feedback.NO_ACCESS)
        return
    index = int(pending.get("step") or 0)
    step = wizard.steps[index] if index < len(wizard.steps) else None
    if step is None or step.is_choice:
        await message.answer(PICK_ONE)
        return
    try:
        value = step.parse(text)
    except ValueError as exc:
        await message.answer(domain_error_text(exc))
        return
    values = {**(pending.get("values") or {}), step.field: value}
    await _advance(message, state, session, wizard=wizard, actor=actor, values=values, after=index + 1)


async def _reopen_after_cancel(message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext, **_kw: Any) -> None:
    # Every form prompt carries the screen it came from; this only runs when that screen is gone.
    await state.update_data({STATE_KEY: None})
    await message.answer(feedback.CANCELLED)


register_cancel_code(CANCEL_CODE, CancelEntry(reopen=_reopen_after_cancel))
