"""Runs the PasarGuard forms of the bot (``app.bot.pg_forms``): open, switch, pick, type and save.

Callback data: ``pgf:o:<form>:<id>`` opens a form; ``pgf:<token>:<h|s|t|p|c|ok>[:...]`` acts on the open one.
Opening and saving check the person's role and the object on the panel; a step between them only changes the
person's own draft.
"""

from __future__ import annotations

import html
import secrets
from typing import Any

import httpx
from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot import pg_forms as forms
from app.bot.nav_input import (
    CLEAR_ANSWER,
    CancelEntry,
    ask_text,
    delete_user_message,
    finish_text_step,
    register_cancel_code,
)
from app.bot.pg_actor import PgContext, PgContextMiddleware
from app.bot.pg_object_forms import NODE_FORM
from app.bot.pg_screens import answer_tap, safe_alert
from app.bot.pg_user_form import USER_FORM
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.db_safe import rollback_quiet
from app.services.pg_action_errors import PANEL_FAILURES

router = Router(name="pg_forms_bot")
router.callback_query.middleware(PgContextMiddleware())

STATE_KEY = "pg_form"
CANCEL_CODE = "pgf"
TYPED_MAX = 4000
FORM_CLOSED = "این فرم دیگر باز نیست؛ دوباره از فهرست بازش کنید."
SEND_TEXT = "مقدار را به‌صورت متن بفرستید."


class PgFormInput(StatesGroup):
    value = State()


async def _read(state: FSMContext) -> forms.Draft | None:
    return forms.draft_from((await state.get_data()).get(STATE_KEY))


async def _keep(state: FSMContext, draft: forms.Draft | None) -> None:
    await state.update_data({STATE_KEY: draft.dump() if draft else None})


async def _edit(callback: CallbackQuery, screen: tuple[str, InlineKeyboardMarkup]) -> None:
    if callback.message:
        await safe_edit_text(callback.message, screen[0], reply_markup=screen[1])


async def open_form(callback: CallbackQuery, ctx: PgContext, key: str, object_id: int) -> None:
    """Load a form fresh from the panel in place of the message; a refusal is an alert."""
    state = ctx.state
    try:
        view = await forms.FORMS[key].load(ctx, object_id)
    except PANEL_FAILURES as exc:
        await rollback_quiet(ctx.session)
        await answer_tap(callback, safe_alert(exc))
        return
    draft = forms.Draft(key, object_id, secrets.token_hex(4), view, values=dict(view.values))
    # A prompt left open on another screen must not take what is typed from here on.
    await state.set_state(None)
    await _keep(state, draft)
    await answer_tap(callback)
    await _edit(callback, forms.home_screen(draft))


async def _tap(callback: CallbackQuery, state: FSMContext, draft: forms.Draft, section: int, position: int) -> None:
    item = draft.field_at(section, position)
    if item is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    if item.kind == forms.TEXT:
        await callback.answer()
        draft.typing = (section, position)
        await _keep(state, draft)
        await ask_text(
            callback, state, prompt=forms.prompt_text(draft, item), cancel_code=CANCEL_CODE, edit=True,
            fsm_state=PgFormInput.value, return_to=f"{forms.ROOT}:{draft.token}:s:{section}",
            quick=forms.prompt_answers(item),
        )
        return
    if forms.opens_picker(item):
        await callback.answer()
        await _edit(callback, forms.picker_screen(draft, section, position, 0))
        return
    if item.kind == forms.TOGGLE:
        draft.values[item.name] = "" if draft.values.get(item.name) else forms.CHECKED
    else:
        draft.values[item.name] = forms.next_choice(item, draft.values)
    await _keep(state, draft)
    await callback.answer(forms.value_text(item, draft.values))
    await _edit(callback, forms.section_screen(draft, section))


async def _choose(
    callback: CallbackQuery, state: FSMContext, draft: forms.Draft, section: int, position: int, index: int
) -> None:
    item = draft.field_at(section, position)
    if item is None or item.kind not in (forms.CHOICE, forms.MULTI) or index >= len(item.options):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    if item.kind == forms.MULTI:
        forms.tick(item, draft.values, item.options[index])
        screen = forms.picker_screen(draft, section, position, index // forms.PICKER_PAGE)
    else:
        draft.values[item.name] = item.options[index].value
        screen = forms.section_screen(draft, section)
    await _keep(state, draft)
    await callback.answer()
    await _edit(callback, screen)


async def _save(callback: CallbackQuery, state: FSMContext, ctx: PgContext, draft: forms.Draft) -> None:
    # The draft is taken before the panel is called, so a second tap meanwhile finds nothing to send again.
    await _keep(state, None)
    try:
        saved = await forms.FORMS[draft.key].save(ctx, draft.object_id, dict(draft.values))
    except httpx.HTTPError as exc:
        # The change may have been made; the form stays closed so it is not repeated blindly.
        await rollback_quiet(ctx.session)
        await answer_tap(callback)
        await _edit(callback, (html.escape(safe_alert(exc)), _result_markup(draft, forms.Saved(""))))
        return
    except PANEL_FAILURES as exc:
        await rollback_quiet(ctx.session)
        await _keep(state, draft)
        await answer_tap(callback, safe_alert(exc))
        return
    await answer_tap(callback)
    await _edit(callback, (f"✅ {html.escape(saved.text)}", _result_markup(draft, saved)))


def _result_markup(draft: forms.Draft, saved: forms.Saved) -> InlineKeyboardMarkup:
    rows = [[kb.back_button(None, draft.view.back)]]
    if saved.next_callback:
        rows = [[InlineKeyboardButton(text=saved.next_label, callback_data=saved.next_callback)]]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _numbers(parts: list[str], count: int) -> list[int] | None:
    """The positions a button carries, or None for data no button of ours has."""
    if len(parts) != count or not all(part.isascii() and part.isdigit() and len(part) <= 10 for part in parts):
        return None
    return [int(part) for part in parts]


async def _act(callback: CallbackQuery, state: FSMContext, ctx: PgContext, draft: forms.Draft, action: str, rest: list[str]) -> None:
    counts = {"h": 0, "ok": 0, "s": 1, "t": 2, "p": 3, "c": 3}
    numbers = _numbers(rest, counts.get(action, -1))
    if numbers is None or (numbers and numbers[0] >= len(draft.view.sections)):
        await callback.answer(feedback.INVALID, show_alert=True)
    elif action == "ok":
        await _save(callback, state, ctx, draft)
    elif action == "t":
        await _tap(callback, state, draft, *numbers)
    elif action == "c":
        await _choose(callback, state, draft, *numbers)
    elif action == "p" and draft.field_at(*numbers[:2]) is None:
        await callback.answer(feedback.INVALID, show_alert=True)
    else:
        await callback.answer()
        screens = {"h": forms.home_screen, "s": forms.section_screen, "p": forms.picker_screen}
        await _edit(callback, screens[action](draft, *numbers))


@router.callback_query(F.data.startswith(f"{forms.ROOT}:"))
async def pg_form_callback(callback: CallbackQuery, state: FSMContext, ctx: PgContext) -> None:
    parts = (callback.data or "").split(":")[1:]
    if await state.get_state() == PgFormInput.value.state:
        await state.set_state(None)
    if parts[0] == "o":
        numbers = _numbers(parts[2:], 1)
        if numbers is None or parts[1] not in forms.FORMS:
            await callback.answer(feedback.INVALID, show_alert=True)
            return
        await open_form(callback, ctx, parts[1], numbers[0])
        return
    draft = await _read(state)
    if draft is None or draft.token != parts[0] or len(parts) < 2:
        await callback.answer(FORM_CLOSED, show_alert=True)
        return
    await _act(callback, state, ctx, draft, parts[1], parts[2:])


@router.callback_query(F.data.in_({"adm:pg:create", "adm:pg:create:tpl", "adm:pg:create:custom"}))
async def pg_user_create_open(callback: CallbackQuery, ctx: PgContext) -> None:
    await open_form(callback, ctx, USER_FORM.key, 0)


# The step-by-step screens of earlier messages: a button that names its object opens the form of today.
@router.callback_query(F.data.regexp(r"^adm:pg:u:\d+:(edit|ed:(name|gb|days|grps))$"))
async def pg_user_edit_open(callback: CallbackQuery, ctx: PgContext) -> None:
    await open_form(callback, ctx, USER_FORM.key, int((callback.data or "").split(":")[3]))


@router.callback_query(F.data == "adm:pg:ncreate")
async def pg_node_create_open(callback: CallbackQuery, ctx: PgContext) -> None:
    await open_form(callback, ctx, NODE_FORM.key, 0)


@router.callback_query(F.data.regexp(r"^adm:pg:((settpl|toggrp|edgrp|nconn):.*|grpdone|edgrpdone)$"))
async def pg_old_step(callback: CallbackQuery) -> None:
    await callback.answer(FORM_CLOSED, show_alert=True)


@router.message(PgFormInput.value)
async def pg_form_value(message: Message, state: FSMContext) -> None:
    draft = await _read(state)
    item = draft.field_at(*draft.typing) if draft and draft.typing else None
    if draft is None or draft.typing is None or item is None:
        await state.set_state(None)
        await message.answer(FORM_CLOSED)
        return
    if item.is_secret:
        # Also when it is refused below: a key sent as a file or too long is still a key.
        await delete_user_message(message)
    text = (message.text or "").strip()
    if not kb.is_cancel_text(text):
        if not text or len(text) > TYPED_MAX:
            await message.answer(SEND_TEXT)
            return
        draft.values[item.name] = "" if item.can_clear and text == CLEAR_ANSWER.value else text
    section, _position = draft.typing
    draft.typing = None
    await state.set_state(None)
    await _keep(state, draft)
    shown, markup = forms.section_screen(draft, section)
    await finish_text_step(message, state, text=shown, inline=markup)


async def _reopen_after_cancel(message: Message, _session: AsyncSession, _db_user: BotUser, state: FSMContext, **_kw: Any) -> None:
    # Every prompt returns to its own section; this only runs when that screen is gone.
    await _keep(state, None)
    await message.answer(feedback.CANCELLED)


register_cancel_code(CANCEL_CODE, CancelEntry(reopen=_reopen_after_cancel))
