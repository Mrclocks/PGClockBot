"""«دلیل‌های رد رسید» editor in the bot: list, texts, show or hide, add, remove.

``owner_router`` serves the platform owner on the main bot, behind the owner-principal middleware;
``shop_router`` serves whoever holds ``shop_settings`` for their own shop. The rules live in
``app.services.receipt_reject_reasons``; these handlers resolve the actor, call it and render.

Callback data: ``rjr:<a|r>:<view>[:<reason reference>[:<chosen number>]]``.
"""

from __future__ import annotations

import html
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.handlers.button_colors import shop_settings_shop_id
from app.bot.nav_input import (
    CancelEntry,
    ask_text,
    cancel_callback,
    delete_user_message,
    finish_text_step,
    register_cancel_code,
)
from app.bot.soft_callback import is_tap
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.customer_trust import score_explainer
from app.services.db_safe import rollback_quiet
from app.services.numbers import to_fa_digits
from app.services.receipt_reject_reasons import (
    CUSTOMER_TEXT_MAX,
    MAX_CUSTOM_REASONS,
    TITLE_MAX,
    ReasonDraft,
    RejectReason,
    RejectReasonError,
    button_label,
    create_reason,
    draft_of,
    duration_choices,
    get_reason,
    list_reasons,
    penalty_choices,
    remove_reason,
    set_enabled,
    update_reason,
)

logger = logging.getLogger(__name__)
owner_router = Router(name="receipt_reason_editor_owner")
shop_router = Router(name="receipt_reason_editor_shop")

ROOT = "rjr"
BTN_ENTRY = "🚫 دلیل‌های رد رسید"
# The settings screen that holds the rejection text, where this editor opens from.
_SETTINGS_SECTION, _SETTINGS_SUB = "texts", "texts"
_BACK = {"a": f"adm:st:sub:{_SETTINGS_SECTION}:{_SETTINGS_SUB}", "r": f"res:st:sub:{_SETTINGS_SECTION}:{_SETTINGS_SUB}"}
_CANCEL_CODES = {"a": "rjr_a", "r": "rjr_r"}
_STATE_KEY = "rjr_target"
# A new reason starts without a penalty; this is how long one lasts once it is set.
NEW_DURATION_DAYS = 90

LIST_TITLE = (
    "🚫 <b>دلیل‌های رد رسید</b>\nموقع رد رسید یکی از این‌ها را می‌زنید و متنش برای مشتری می‌رود. "
    "یکی را برای ویرایش باز کنید."
)
ASK_TITLE = f"عنوان دلیل را بفرستید؛ فقط بررسی‌کننده‌ها آن را می‌بینند (حداکثر {TITLE_MAX} نویسه)."
ASK_TEXT = f"متنی را که مشتری می‌بیند بفرستید؛ محترمانه و بدون اتهام (حداکثر {CUSTOMER_TEXT_MAX} نویسه)."


class OwnerReasonInput(StatesGroup):
    title = State()
    text = State()


class ShopReasonInput(StatesGroup):
    title = State()
    text = State()


@dataclass(frozen=True, slots=True)
class Actor:
    """Who edits: the platform (``shop_id`` None) or one shop."""

    audience: str
    shop_id: int | None

    def data(self, view: str, ref: str = "") -> str:
        return ":".join(part for part in (ROOT, self.audience, view, ref) if part)

    @property
    def states(self) -> type[StatesGroup]:
        return OwnerReasonInput if self.audience == "a" else ShopReasonInput


View = tuple[str, InlineKeyboardMarkup]


def reason_list_rows(sec_id: str, sub_id: str, *, for_reseller: bool) -> list[list[InlineKeyboardButton]]:
    """The editor's button under the settings screen that holds the rejection text."""
    if (sec_id, sub_id) != (_SETTINGS_SECTION, _SETTINGS_SUB):
        return []
    return [[_button(BTN_ENTRY, f"{ROOT}:{'r' if for_reseller else 'a'}:l")]]


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


def _markup(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def list_view(actor: Actor, reasons: list[RejectReason]) -> View:
    rows = [
        [_button(f"{'' if reason.is_enabled else '⏸ '}{button_label(reason.title)}", actor.data("g", reason.ref))]
        for reason in reasons
    ]
    if sum(not reason.is_system for reason in reasons) < MAX_CUSTOM_REASONS:
        rows.append([_button("➕ دلیل تازه", actor.data("n"))])
    rows.append([kb.back_button(None, _BACK[actor.audience])])
    return "\n\n".join((LIST_TITLE, *score_explainer())), _markup(rows)


def card_view(actor: Actor, reason: RejectReason) -> View:
    text = (
        f"🚫 <b>{html.escape(reason.title)}</b>\n"
        f"وضعیت: {'نمایش در فهرست رد ✅' if reason.is_enabled else 'پنهان ⏸'}\n"
        f"کسر امتیاز اعتماد: {to_fa_digits(reason.penalty)}، {_duration_label(reason.duration_days)}\n\n"
        f"پیام مشتری:\n<blockquote>{html.escape(reason.customer_text)}</blockquote>"
    )
    edit = [_button("✏️ پیام مشتری", actor.data("t", reason.ref))]
    if not reason.is_system:
        edit.insert(0, _button("✏️ عنوان", actor.data("i", reason.ref)))
    numbers = [_button("📉 کسر امتیاز", actor.data("p", reason.ref)), _button("⏳ مدت اثر", actor.data("d", reason.ref))]
    rows = [edit, numbers, [_button("⏸ پنهان کن" if reason.is_enabled else "▶️ نشان بده", actor.data("e", reason.ref))]]
    if not reason.is_system:
        rows.append([_button("🗑 حذف دلیل", actor.data("x", reason.ref))])
    elif reason.is_changed:
        rows.append([_button("↩️ برگشت به پیش‌فرض", actor.data("x", reason.ref))])
    rows.append([kb.back_button(None, actor.data("l"))])
    return text, _markup(rows)


def _remove_view(actor: Actor, reason: RejectReason) -> View:
    title = html.escape(reason.title)
    if reason.is_system:
        text = f"دلیل «{title}» به تنظیم پیش‌فرض برگردد؟ تغییرهای شما پاک می‌شود."
        action = "↩️ بله، برگردد"
    else:
        text = f"⚠️ دلیل «{title}» حذف شود؟ رسیدهایی که با آن رد شده‌اند تغییری نمی‌کنند."
        action = "🗑 بله، حذف شود"
    return text, _markup(
        [[_button(action, actor.data("X", reason.ref))], [kb.back_button(None, actor.data("g", reason.ref))]]
    )


def _duration_label(days: int | None) -> str:
    return f"{to_fa_digits(days)} روز" if days else "همیشگی"


def _choices_view(actor: Actor, reason: RejectReason, view: str) -> View:
    """The picker of one number: a tap saves it and returns to the reason."""
    if view == "p":
        prompt, current = "چند امتیاز از اعتماد مشتری کم شود؟", reason.penalty
        options = [(value, to_fa_digits(value) if value else "بی‌اثر") for value in penalty_choices(current)]
    else:
        prompt, current = "این کسر تا چه مدت حساب شود؟", reason.duration_days
        options = [(value, _duration_label(value)) for value in duration_choices(current)]
    buttons = [
        _button(f"{'✅ ' if value == current else ''}{label}", f"{actor.data(view.upper(), reason.ref)}:{value or 0}")
        for value, label in options
    ]
    rows = [buttons[start:start + 3] for start in range(0, len(buttons), 3)]
    rows.append([kb.back_button(None, actor.data("g", reason.ref))])
    return f"🚫 <b>{html.escape(reason.title)}</b>\n{prompt}", _markup(rows)


async def _save_choice(session: AsyncSession, actor: Actor, ref: str, view: str, raw: str) -> View:
    draft = draft_of(await _one(session, actor, ref))
    value = int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 4 else -1
    changed = replace(draft, penalty=value) if view == "P" else replace(draft, duration_days=value or None)
    return card_view(actor, await update_reason(session, actor.shop_id, ref, changed))


async def _all(session: AsyncSession, actor: Actor) -> list[RejectReason]:
    return await list_reasons(session, actor.shop_id, include_disabled=True)


async def _one(session: AsyncSession, actor: Actor, ref: str) -> RejectReason:
    return await get_reason(session, actor.shop_id, ref, include_disabled=True)


async def _view_list(session: AsyncSession, actor: Actor, _ref: str) -> View:
    return list_view(actor, await _all(session, actor))


async def _view_card(session: AsyncSession, actor: Actor, ref: str) -> View:
    return card_view(actor, await _one(session, actor, ref))


async def _view_toggle(session: AsyncSession, actor: Actor, ref: str) -> View:
    reason = await _one(session, actor, ref)
    return card_view(actor, await set_enabled(session, actor.shop_id, ref, not reason.is_enabled))


async def _view_penalty(session: AsyncSession, actor: Actor, ref: str) -> View:
    return _choices_view(actor, await _one(session, actor, ref), "p")


async def _view_duration(session: AsyncSession, actor: Actor, ref: str) -> View:
    return _choices_view(actor, await _one(session, actor, ref), "d")


async def _view_remove_ask(session: AsyncSession, actor: Actor, ref: str) -> View:
    return _remove_view(actor, await _one(session, actor, ref))


async def _view_remove(session: AsyncSession, actor: Actor, ref: str) -> View:
    is_gone = await remove_reason(session, actor.shop_id, ref)
    return await (_view_list if is_gone else _view_card)(session, actor, ref)


_VIEWS: dict[str, Callable[[AsyncSession, Actor, str], Awaitable[View]]] = {
    "l": _view_list,
    "g": _view_card,
    "e": _view_toggle,
    "p": _view_penalty,
    "d": _view_duration,
    "x": _view_remove_ask,
    "X": _view_remove,
}
# Views that save the number at the end of the callback: penalty and duration (0 = for good).
_SAVED_CHOICES = frozenset({"P", "D"})
# Views that wait for typed text: (prompt, state name, whether it edits a stored reason).
_PROMPTS: dict[str, tuple[str, str, bool]] = {
    "n": (ASK_TITLE, "title", False),
    "i": (ASK_TITLE, "title", True),
    "t": (ASK_TEXT, "text", True),
}


async def _ask(target: CallbackQuery | Message, state: FSMContext, actor: Actor, prompt: str, step: str) -> None:
    await ask_text(
        target, state, prompt=prompt, cancel_code=_CANCEL_CODES[actor.audience],
        fsm_state=getattr(actor.states, step), edit=is_tap(target),
        cancel_button=kb.back_button(None, cancel_callback(_CANCEL_CODES[actor.audience])),
    )


async def handle_callback(callback: CallbackQuery, session: AsyncSession, state: FSMContext, actor: Actor) -> None:
    parts = (callback.data or "").split(":")
    view, ref = parts[2] if len(parts) > 2 else "", parts[3] if len(parts) > 3 else ""
    try:
        if view in _PROMPTS:
            prompt, step, edits_stored = _PROMPTS[view]
            stored = (await _one(session, actor, ref)).ref if edits_stored else ""
            await state.update_data({_STATE_KEY: {"ref": stored}})
            await _ask(callback, state, actor, prompt, step)
        elif view in _VIEWS or (view in _SAVED_CHOICES and len(parts) == 5):
            text, markup = await (
                _VIEWS[view](session, actor, ref) if view in _VIEWS
                else _save_choice(session, actor, ref, view, parts[4])
            )
            await session.commit()
            if callback.message:
                await safe_edit_text(callback.message, text, reply_markup=markup)
        else:
            await callback.answer(feedback.INVALID, show_alert=True)
            return
    except RejectReasonError as exc:
        await rollback_quiet(session)
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer()


async def _save(session: AsyncSession, actor: Actor, target: dict[str, Any], step: str, typed: str) -> RejectReason:
    ref = str(target.get("ref") or "")
    if ref:
        draft = draft_of(await _one(session, actor, ref))
        changed = replace(draft, title=typed) if step == "title" else replace(draft, customer_text=typed)
        return await update_reason(session, actor.shop_id, ref, changed)
    return await create_reason(session, actor.shop_id, ReasonDraft(str(target.get("title") or ""), typed, duration_days=NEW_DURATION_DAYS))


async def handle_message(message: Message, session: AsyncSession, state: FSMContext, actor: Actor) -> None:
    if kb.is_cancel_text(message.text):
        text, markup = await _view_after_cancel(session, state, actor)
        await delete_user_message(message)
        await finish_text_step(message, state, text=text, inline=markup)
        return
    step = (await state.get_state() or "").rsplit(":", 1)[-1]
    target = dict((await state.get_data()).get(_STATE_KEY) or {})
    typed = (message.text or "").strip()
    if step == "title" and not target.get("ref"):
        # A new reason: the title is checked when it is saved, with the text of the next step.
        if not typed or len(typed) > TITLE_MAX:
            await message.answer(ASK_TITLE)
            return
        await state.update_data({_STATE_KEY: {"ref": "", "title": typed}})
        await _ask(message, state, actor, ASK_TEXT, "text")
        return
    try:
        reason = await _save(session, actor, target, step, typed)
        await session.commit()
    except RejectReasonError as exc:
        # The prompt stays open so a corrected text can be sent.
        await rollback_quiet(session)
        await message.answer(to_fa_digits(html.escape(str(exc))))
        return
    await state.set_state(None)
    await delete_user_message(message)
    text, markup = card_view(actor, reason)
    await finish_text_step(message, state, text=text, inline=markup)


async def _view_after_cancel(session: AsyncSession, state: FSMContext, actor: Actor) -> View:
    """Back to the reason being edited, or to the list when it is new or gone; nothing is saved."""
    ref = ((await state.get_data()).get(_STATE_KEY) or {}).get("ref")
    await state.set_state(None)
    if ref:
        try:
            return await _view_card(session, actor, ref)
        except RejectReasonError:
            logger.debug("receipt reason %s is gone; showing the list", ref)
    return await _view_list(session, actor, "")


_OWNER = Actor(audience="a", shop_id=None)


@owner_router.callback_query(F.data.startswith(f"{ROOT}:a:"))
async def owner_reasons(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    # The owner-principal middleware on this router already admitted the actor.
    await handle_callback(callback, session, state, _OWNER)


@owner_router.message(OwnerReasonInput.title)
@owner_router.message(OwnerReasonInput.text)
async def owner_reason_input(message: Message, session: AsyncSession, state: FSMContext) -> None:
    await handle_message(message, session, state, _OWNER)


async def _shop_actor(
    session: AsyncSession, db_user: BotUser, *, is_reseller_bot: bool, reseller_owner_id: int | None
) -> Actor | None:
    shop_id = await shop_settings_shop_id(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    return Actor(audience="r", shop_id=shop_id) if shop_id else None


@shop_router.callback_query(F.data.startswith(f"{ROOT}:r:"))
async def shop_reasons(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await _shop_actor(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        await callback.answer(feedback.NO_SHOP_SETTINGS_ACCESS, show_alert=True)
        return
    await handle_callback(callback, session, state, actor)


@shop_router.message(ShopReasonInput.title)
@shop_router.message(ShopReasonInput.text)
async def shop_reason_input(
    message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await _shop_actor(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        await state.set_state(None)
        await message.answer(feedback.NO_SHOP_SETTINGS_ACCESS)
        return
    await handle_message(message, session, state, actor)


async def _reopen_owner(message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext, **_kw: Any) -> None:
    text, markup = await _view_after_cancel(session, state, _OWNER)
    await safe_edit_text(message, text, reply_markup=markup)


async def _reopen_shop(
    message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext,
    *, is_reseller_bot: bool = False, reseller_owner_id: int | None = None, **_kw: Any,
) -> None:
    actor = await _shop_actor(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is not None:
        text, markup = await _view_after_cancel(session, state, actor)
        await safe_edit_text(message, text, reply_markup=markup)


register_cancel_code(_CANCEL_CODES["a"], CancelEntry(reopen=_reopen_owner))
register_cancel_code(_CANCEL_CODES["r"], CancelEntry(reopen=_reopen_shop))
