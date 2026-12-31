"""«سرویس بررسی رسید» in the main bot: list, switch, connection test, address and token.

Only the platform owner reaches this router (the owner-principal middleware). The rules live in
``app.services.receipt_verifier_config``; the token is deleted from the chat and never shown.

Callback data: ``rvf:<view>[:<main|shop id>]``.
"""

from __future__ import annotations

import html
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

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
    cancel_callback,
    delete_user_message,
    finish_text_step,
    register_cancel_code,
)
from app.bot.soft_callback import is_tap
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.db_safe import rollback_quiet
from app.services.numbers import to_fa_digits
from app.services.receipt_verifier import check_connection
from app.services.receipt_verifier_config import (
    OUTCOME_LABELS,
    TOKEN_MIN,
    Outcome,
    VerifierConfigError,
    VerifierDraft,
    VerifierRow,
    add_verifier,
    checked_url,
    get_verifier,
    list_verifiers,
    open_shops,
    remove_verifier,
    server_shop_labels,
    shop_of_key,
    toggle_verifier,
    update_verifier,
)

router = Router(name="receipt_verifier_bot")

ROOT = "rvf"
BTN_ENTRY = "🛰 سرویس بررسی رسید"
# The settings screen this one opens from: «خرید» › «بررسی رسید».
_SETTINGS_SECTION, _SETTINGS_SUB = "buy", "receipt_dup"
_BACK = f"adm:st:sub:{_SETTINGS_SECTION}:{_SETTINGS_SUB}"
_CANCEL_CODE = "rvf"
_STATE_KEY = "rvf_target"
# One keyboard holds at most a hundred buttons; the panel lists every shop.
LIST_LIMIT = 50
# Shorter than any token, so it can never be one.
_SAME_TOKEN = "same"

TITLE = "🛰 <b>سرویس بررسی رسید</b>"
WARNING = (
    "عکس رسید و شمارهٔ کامل کارت مقصد برای سرویس می‌رود و جوابش می‌تواند سفارش را تأیید یا رد کند. "
    "فقط سرویس مورد اعتماد را وصل کنید."
)
ASK_URL = "آدرس سرویس را بفرستید؛ با https شروع شود."
ASK_TOKEN = f"رمز سرویس را بفرستید؛ دست‌کم {to_fa_digits(TOKEN_MIN)} نویسه. پیام شما بلافاصله از چت پاک می‌شود."

View = tuple[str, InlineKeyboardMarkup]


class VerifierInput(StatesGroup):
    url = State()
    token = State()


def verifier_rows(sec_id: str, sub_id: str) -> list[list[InlineKeyboardButton]]:
    """This screen's button under the settings screen of receipt review."""
    return [[_button(BTN_ENTRY, f"{ROOT}:l")]] if (sec_id, sub_id) == (_SETTINGS_SECTION, _SETTINGS_SUB) else []


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


def _markup(rows: list[list[InlineKeyboardButton]], back: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[*rows, [kb.back_button(None, back)]])


async def _view_list(session: AsyncSession, _key: str) -> View:
    verifiers = (await list_verifiers(session))[:LIST_LIMIT]
    rows = [
        [_button(f"{'✅' if v.is_enabled else '⏸'}{' ⚠️' if v.problem else ''} {v.shop_label}", f"{ROOT}:g:{v.key}")]
        for v in verifiers
    ]
    if await open_shops(session):
        rows.append([_button("➕ سرویس جدید", f"{ROOT}:n")])
    parts = [TITLE, WARNING]
    if not verifiers:
        parts.append("سرویسی وصل نیست.")
    if named := await server_shop_labels(session):
        parts.append(f"از متغیرهای سرور تنظیم شده: {html.escape('، '.join(named))}")
    return "\n\n".join(parts), _markup(rows, _BACK)


def card_view(verifier: VerifierRow, note: str = "") -> View:
    last = OUTCOME_LABELS[verifier.last_outcome] if verifier.last_outcome else "هنوز تماسی نبوده"
    text = (
        f"🛰 <b>{html.escape(verifier.shop_label)}</b>\n"
        f"وضعیت: {'روشن ✅' if verifier.is_enabled else 'خاموش ⏸'}\n"
        f"آدرس: <code>{html.escape(verifier.url)}</code>\n"
        f"رمز: ✅ تنظیم شده\n"
        f"آخرین تماس: {last}"
    )
    key = verifier.key
    rows = [
        [_button("⏸ خاموش کن" if verifier.is_enabled else "▶️ روشن کن", f"{ROOT}:{'f' if verifier.is_enabled else 'o'}:{key}"),
         _button("🔄 تست اتصال", f"{ROOT}:t:{key}")],
        [_button("✏️ آدرس و رمز", f"{ROOT}:u:{key}"), _button("🗑 حذف", f"{ROOT}:x:{key}")],
    ]
    return f"{note}\n\n{text}" if note else text, _markup(rows, f"{ROOT}:l")


async def _view_card(session: AsyncSession, key: str) -> View:
    return card_view(await get_verifier(session, shop_of_key(key)))


async def _view_on(session: AsyncSession, key: str) -> View:
    await toggle_verifier(session, shop_of_key(key), is_enabled=True)
    return await _view_card(session, key)


async def _view_off(session: AsyncSession, key: str) -> View:
    await toggle_verifier(session, shop_of_key(key), is_enabled=False)
    return await _view_card(session, key)


async def _view_test(session: AsyncSession, key: str) -> View:
    shop_id = shop_of_key(key)
    outcome = await check_connection(session, shop_id)
    mark = "✅" if outcome is Outcome.OK else "⚠️"
    return card_view(await get_verifier(session, shop_id), f"{mark} تست اتصال: سرویس {OUTCOME_LABELS[outcome]}.")


async def _view_shops(session: AsyncSession, _key: str) -> View:
    shops = await open_shops(session)
    rows = [[_button(label, f"{ROOT}:a:{key}")] for key, label in shops[:LIST_LIMIT]]
    more = "\nبقیهٔ فروشگاه‌ها در پنل وب هستند." if len(shops) > LIST_LIMIT else ""
    return f"{TITLE}\nبرای کدام فروشگاه؟{more}", _markup(rows, f"{ROOT}:l")


async def _view_remove_ask(session: AsyncSession, key: str) -> View:
    verifier = await get_verifier(session, shop_of_key(key))
    text = (
        f"⚠️ سرویس «{html.escape(verifier.shop_label)}» حذف شود؟ "
        "رسیدهای بازی که به آن سپرده شده‌اند به ادمین می‌رسند."
    )
    return text, _markup([[_button("🗑 بله، حذف شود", f"{ROOT}:X:{key}")]], f"{ROOT}:g:{key}")


async def _view_remove(session: AsyncSession, key: str) -> View:
    await remove_verifier(session, shop_of_key(key))
    return await _view_list(session, "")


_VIEWS: dict[str, Callable[[AsyncSession, str], Awaitable[View]]] = {
    "l": _view_list,
    "g": _view_card,
    "o": _view_on,
    "f": _view_off,
    "t": _view_test,
    "n": _view_shops,
    "x": _view_remove_ask,
    "X": _view_remove,
}


async def _ask(
    target: CallbackQuery | Message, state: FSMContext, prompt: str, step: State, quick: tuple[QuickAnswer, ...] = ()
) -> None:
    await ask_text(
        target, state, prompt=prompt, cancel_code=_CANCEL_CODE, fsm_state=step, edit=is_tap(target),
        cancel_button=kb.back_button(None, cancel_callback(_CANCEL_CODE)), quick=quick,
    )


async def _start_input(callback: CallbackQuery, session: AsyncSession, state: FSMContext, view: str, key: str) -> None:
    """Ask for the address: of a shop's first service (``a``) or of the saved one (``u``)."""
    shop_id = shop_of_key(key)
    saved_url = (await get_verifier(session, shop_id)).url if view == "u" else ""
    await state.update_data({_STATE_KEY: {"key": key, "saved_url": saved_url}})
    quick = (QuickAnswer("↩️ همین آدرس", saved_url),) if saved_url else ()
    await _ask(callback, state, ASK_URL, VerifierInput.url, quick)


@router.callback_query(F.data.startswith(f"{ROOT}:"))
async def verifier_callback(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    _root, view, key = [*(callback.data or "").split(":"), "", ""][:3]
    if view == "t":
        # The service may take seconds; answered first so the button does not hang.
        await callback.answer("در حال تست…")
    try:
        if view in {"a", "u"}:
            await _start_input(callback, session, state, view, key)
        elif view in _VIEWS:
            text, markup = await _VIEWS[view](session, key)
            await session.commit()
            if callback.message:
                await safe_edit_text(callback.message, text, reply_markup=markup)
        else:
            await callback.answer(feedback.INVALID, show_alert=True)
            return
    except VerifierConfigError as exc:
        await rollback_quiet(session)
        await callback.answer(str(exc), show_alert=True)
        return
    if view != "t":
        await callback.answer()


async def _save(session: AsyncSession, target: dict[str, Any], typed: str) -> VerifierRow:
    shop_id, url = shop_of_key(str(target.get("key") or "")), str(target.get("url") or "")
    if target.get("saved_url"):
        token = "" if typed == _SAME_TOKEN else typed
        current = await get_verifier(session, shop_id)
        await update_verifier(session, shop_id, VerifierDraft(url, token, current.is_enabled))
    else:
        # Starts switched off: the owner tests it first and then turns it on.
        await add_verifier(session, shop_id, VerifierDraft(url, typed))
    await session.commit()
    return await get_verifier(session, shop_id)


async def _ask_token(message: Message, state: FSMContext, target: dict[str, Any], typed: str) -> None:
    url, saved_url = checked_url(typed), str(target.get("saved_url") or "")
    await state.update_data({_STATE_KEY: {**target, "url": url}})
    # Another host never gets the saved token, so keeping it is offered only for the same one.
    is_same_host = bool(saved_url) and urlsplit(saved_url).hostname == urlsplit(url).hostname
    quick = (QuickAnswer("↩️ همان رمز قبلی", _SAME_TOKEN),) if is_same_host else ()
    await _ask(message, state, ASK_TOKEN, VerifierInput.token, quick)


async def _view_after_cancel(session: AsyncSession, state: FSMContext) -> View:
    """Back to the service being edited, or to the list when it is new or gone; nothing is saved."""
    target = (await state.get_data()).get(_STATE_KEY) or {}
    await state.set_state(None)
    if target.get("saved_url"):
        try:
            return await _view_card(session, str(target.get("key") or ""))
        except VerifierConfigError:
            return await _view_list(session, "")
    return await _view_list(session, "")


@router.message(VerifierInput.url)
@router.message(VerifierInput.token)
async def verifier_input(message: Message, session: AsyncSession, state: FSMContext) -> None:
    step = await state.get_state()
    # First of all: whatever happens next, a typed token does not stay in the chat.
    await delete_user_message(message)
    if kb.is_cancel_text(message.text):
        text, markup = await _view_after_cancel(session, state)
        await finish_text_step(message, state, text=text, inline=markup)
        return
    target, typed = dict((await state.get_data()).get(_STATE_KEY) or {}), (message.text or "").strip()
    try:
        if step == VerifierInput.url.state:
            await _ask_token(message, state, target, typed)
            return
        verifier = await _save(session, target, typed)
    except VerifierConfigError as exc:
        # The prompt stays open so a corrected value can be sent.
        await rollback_quiet(session)
        await message.answer(html.escape(str(exc)))
        return
    await state.set_state(None)
    text, markup = card_view(verifier)
    await finish_text_step(message, state, text=text, inline=markup)


async def _reopen(message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext, **_kw: Any) -> None:
    text, markup = await _view_after_cancel(session, state)
    await safe_edit_text(message, text, reply_markup=markup)


register_cancel_code(_CANCEL_CODE, CancelEntry(reopen=_reopen))
