"""Bot editor of the card, link-gateway and crypto-wallet lists (owner and shop settings).

The method's settings button opens its list. «➕ افزودن» asks the entry's fields one by one (a
wallet's coin and network are also offered as buttons); tapping an entry edits any of its fields,
its bot button colour, its state and its place, as the web form does. The list links to the
method's general settings (help text, button text).

``owner_router`` serves the platform owner on the main bot, behind the owner-principal
middleware; ``shop_router`` serves a shop owner for their own shop only. The rules live in
``app.services.payment_destination_edits``; these handlers parse, check the actor, call it and
render. Callback data: ``pde:<a|r>:<kind>:<view>[:<item id>[:<arg>]]``.
"""

from __future__ import annotations

import html
from dataclasses import dataclass

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.handlers.button_colors import shop_settings_shop_id
from app.bot.handlers.crypto_rate_editor import entry_button as crypto_rate_entry_button
from app.bot.nav_input import ask_text, delete_user_message, finish_text_step
from app.bot.soft_callback import is_tap
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services import payment_destination_edits as edits
from app.services.payment_destinations import MAX_ITEMS
from app.services.user_errors import domain_error_text

owner_router = Router(name="payment_destinations_owner")
shop_router = Router(name="payment_destinations_shop")

ROOT = "pde"
# Settings subsection (same ids in the owner and shop settings) holding each list's general settings.
SETTINGS_SUB = {"c": "card", "g": "gateway", "w": "crypto"}
SETTINGS_TITLES = {"c": "کارت به کارت", "g": "درگاه لینک", "w": "رمزارز"}
_PREFIX = {"a": "adm", "r": "res"}
# The shop-wide crypto conversion values also open the per-asset rate editor.
CRYPTO_RATE_SUB = "crypto_rate"
# One-tap values of a new or edited crypto wallet; any other value can still be typed.
QUICK_PICKS: dict[tuple[str, str], tuple[str, ...]] = {
    ("w", "asset"): ("USDT", "TRX", "TON", "BTC", "ETH", "LTC"),
    ("w", "network"): ("TRC20", "TON", "BEP20", "ERC20", "BTC", "LTC"),
}
# l list, n add, Q quick pick, i entry, x/X delete, c/C colour, t edit a field, e state, o order.
VIEWS = frozenset({"l", "n", "Q", "i", "x", "X", "c", "C", "t", "e", "o"})
LIST_HINT = "روی هر مورد بزنید تا ویرایش شود. ترتیب همین فهرست، ترتیب نمایش به مشتری است."
EMPTY_LIST = "هنوز موردی ندارید؛ با «➕ افزودن» اولی را بسازید."
STYLE_PROMPT = "🎨 <b>رنگ دکمه در ربات</b>\n«پیش‌فرض» همان رنگ دکمهٔ این روش پرداخت را می‌گیرد."
_CANCEL_CODES = {"a": "adm_set", "r": "rs_set"}
_STATE_KEY = "pde_new"
DELETE_CONFIRM = "⚠️ «{label}» از فهرست حذف شود؟ مشتری‌ها دیگر آن را نمی‌بینند."


class OwnerDestinationInput(StatesGroup):
    value = State()


class ShopDestinationInput(StatesGroup):
    value = State()


@dataclass(frozen=True, slots=True)
class Actor:
    """Who edits: the platform (``shop_id`` None) or one shop."""

    audience: str
    shop_id: int | None

    def data(self, kind: str, view: str, *args: object) -> str:
        return ":".join([ROOT, self.audience, kind, view, *(str(a) for a in args)])

    def settings(self, path: str) -> str:
        return f"{_PREFIX[self.audience]}:{path}"

    @property
    def input_state(self) -> State:
        return ShopDestinationInput.value if self.audience == "r" else OwnerDestinationInput.value


def destination_list_rows(sec_id: str, sub_id: str, *, for_reseller: bool) -> list[list[InlineKeyboardButton]]:
    """Extra rows of a payment settings field list: the per-asset rate editor of the crypto conversion."""
    if sec_id == "pay" and sub_id == CRYPTO_RATE_SUB:
        return [[crypto_rate_entry_button(for_reseller=for_reseller)]]
    return []


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


def _markup(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def list_view(actor: Actor, kind: str, items: list[dict]) -> tuple[str, InlineKeyboardMarkup]:
    label = edits.LABELS[kind]
    rows = [
        [_button(f"{'✅' if item.get('enabled', True) else '⏸'} {label(item)}", actor.data(kind, "i", item["id"]))]
        for item in items
    ]
    if len(items) < MAX_ITEMS:
        rows.append([_button("➕ افزودن", actor.data(kind, "n"))])
    if kind == "w" and items:
        # A new wallet's asset starts unconverted; its rate is one tap away.
        rows.append([crypto_rate_entry_button(for_reseller=actor.audience == "r")])
    rows.append([_button(f"⚙️ تنظیمات {SETTINGS_TITLES[kind]}", actor.settings(f"st:sub:pay:{SETTINGS_SUB[kind]}"))])
    rows.append([kb.back_button(None, actor.settings("st:sec:pay"))])
    title = f"📋 <b>{edits.KINDS[kind].title}</b>"
    body = LIST_HINT if items else EMPTY_LIST
    return f"{title}\n{body}", _markup(rows)


def _details(kind: str, item: dict) -> str:
    lines = [
        f"{edits.FIELD_LABELS[field]}: <code>{html.escape(str(item.get(field) or '—'))}</code>"
        for field, _prompt in edits.KINDS[kind].steps
    ]
    colour = edits.STYLE_CHOICES[edits.style_code(item)][1]
    lines.append(f"رنگ دکمه: {colour}")
    lines.append(f"وضعیت: {'روشن ✅' if item.get('enabled', True) else 'خاموش ⏸'}")
    return "\n".join(lines)


def item_view(
    actor: Actor, kind: str, item: dict, *, count: int, notice: str = ""
) -> tuple[str, InlineKeyboardMarkup]:
    iid = item["id"]
    enabled = item.get("enabled", True)
    edits_row = [
        _button(f"✏️ {edits.FIELD_LABELS[field]}", actor.data(kind, "t", iid, field))
        for field, _prompt in edits.KINDS[kind].steps
    ]
    rows = [[_button("⏸ خاموش کن" if enabled else "▶️ روشن کن", actor.data(kind, "e", iid, "0" if enabled else "1"))]]
    rows += kb.pack_long_list(edits_row)
    rows.append([_button("🎨 رنگ دکمه", actor.data(kind, "c", iid))])
    if count > 1:
        rows.append([_button("⬆️ بالاتر", actor.data(kind, "o", iid, "u")), _button("⬇️ پایین‌تر", actor.data(kind, "o", iid, "d"))])
    rows.append([_button("🗑 حذف", actor.data(kind, "x", iid))])
    rows.append([kb.back_button(None, actor.data(kind, "l"))])
    head = f"{html.escape(notice)}\n\n" if notice else ""
    return f"{head}📋 <b>{html.escape(edits.LABELS[kind](item))}</b>\n{_details(kind, item)}", _markup(rows)


def style_view(actor: Actor, kind: str, item: dict) -> tuple[str, InlineKeyboardMarkup]:
    current = edits.style_code(item)
    buttons = [
        _button(f"{'✅ ' if code == current else ''}{label}", actor.data(kind, "C", item["id"], code))
        for code, (_style, label) in edits.STYLE_CHOICES.items()
    ]
    rows = kb.pack_long_list(buttons)
    rows.append([kb.back_button(None, actor.data(kind, "i", item["id"]))])
    return STYLE_PROMPT, _markup(rows)


def confirm_view(actor: Actor, kind: str, item: dict) -> tuple[str, InlineKeyboardMarkup]:
    rows = [
        [_button("🗑 بله، حذف شود", actor.data(kind, "X", item["id"]))],
        [kb.back_button(None, actor.data(kind, "i", item["id"]))],
    ]
    return DELETE_CONFIRM.format(label=html.escape(edits.LABELS[kind](item))), _markup(rows)


def view_for(actor: Actor, kind: str, items: list[dict], iid: str, *, notice: str = "") -> tuple[str, InlineKeyboardMarkup]:
    item = edits.find_item(items, iid)
    return item_view(actor, kind, item, count=len(items), notice=notice) if item else list_view(actor, kind, items)


def _quick_picks(actor: Actor, kind: str, field: str) -> InlineKeyboardMarkup | None:
    """Common values of a crypto wallet's asset and network, one tap instead of typing."""
    picks = QUICK_PICKS.get((kind, field))
    if not picks:
        return None
    return _markup(kb.pack_long_list([_button(value, actor.data(kind, "Q", value)) for value in picks]))


async def _show(target: Message | CallbackQuery, state: FSMContext, view: tuple[str, InlineKeyboardMarkup]) -> None:
    if is_tap(target):
        if target.message:
            await safe_edit_text(target.message, view[0], reply_markup=view[1])
        return
    await finish_text_step(target, state, text=view[0], inline=view[1])


async def _ask(
    target: Message | CallbackQuery, state: FSMContext, actor: Actor, *, kind: str, pending: dict, prompt: str, back: str
) -> None:
    await state.update_data({_STATE_KEY: pending})
    field = pending.get("field") or edits.KINDS[kind].steps[int(pending.get("step") or 0)][0]
    await ask_text(
        target,
        state,
        prompt=f"📋 <b>{edits.KINDS[kind].title}</b>\n{html.escape(prompt)}",
        cancel_code=_CANCEL_CODES[actor.audience],
        fsm_state=actor.input_state,
        extra_inline=_quick_picks(actor, kind, field),
        edit=is_tap(target),
        return_to=back,
    )


async def _ask_new(target: Message | CallbackQuery, state: FSMContext, actor: Actor, kind: str, step: int, values: dict) -> None:
    prompt = edits.KINDS[kind].steps[step][1]
    await _ask(
        target, state, actor, kind=kind, pending={"kind": kind, "step": step, "values": values},
        prompt=prompt, back=actor.data(kind, "l"),
    )


async def _change(session: AsyncSession, actor: Actor, kind: str, view: str, iid: str, arg: str) -> list[dict]:
    shop_id = actor.shop_id
    if view == "e" and arg in {"0", "1"}:
        return await edits.set_item_enabled(session, kind, shop_id, iid, on=arg == "1")
    if view == "C":
        return await edits.set_item_style(session, kind, shop_id, iid, arg)
    if view == "o":
        return await edits.move_item(session, kind, shop_id, iid, up=arg == "u")
    if view == "X":
        return await edits.delete_item(session, kind, shop_id, iid)
    raise ValueError(feedback.INVALID)


async def _screen(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, actor: Actor, parts: list[str]
) -> tuple[str, InlineKeyboardMarkup] | None:
    """The screen a callback leads to; None when it opened a text prompt instead."""
    kind, view = parts[2], parts[3]
    iid = parts[4] if len(parts) > 4 else ""
    arg = parts[5] if len(parts) > 5 else ""
    if view not in VIEWS:
        raise ValueError(feedback.INVALID)
    if view == "Q":
        return await _quick_pick(callback, session, state, actor, kind, iid)
    items = await edits.list_items(session, kind, actor.shop_id)
    if view == "l":
        return list_view(actor, kind, items)
    if view == "n":
        if len(items) >= MAX_ITEMS:
            raise ValueError(edits.FULL_LIST)
        await _ask_new(callback, state, actor, kind, 0, {})
        return None
    item = edits.find_item(items, iid)
    if item is None:
        return list_view(actor, kind, items)
    if view == "i":
        return view_for(actor, kind, items, iid)
    if view == "x":
        return confirm_view(actor, kind, item)
    if view == "c":
        return style_view(actor, kind, item)
    if view == "t" and arg in {field for field, _prompt in edits.KINDS[kind].steps}:
        await _ask(
            callback, state, actor, kind=kind, pending={"kind": kind, "edit": iid, "field": arg},
            prompt=dict(edits.KINDS[kind].steps)[arg], back=actor.data(kind, "i", iid),
        )
        return None
    items = await _change(session, actor, kind, view, iid, arg)
    return list_view(actor, kind, items) if view == "X" else view_for(actor, kind, items, iid)


async def handle_callback(callback: CallbackQuery, session: AsyncSession, state: FSMContext, actor: Actor) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) < 4 or parts[2] not in edits.KINDS:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    try:
        screen = await _screen(callback, session, state, actor, parts)
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    await callback.answer()
    if screen is not None and callback.message:
        await safe_edit_text(callback.message, screen[0], reply_markup=screen[1])


async def _clear(state: FSMContext) -> None:
    await state.set_state(None)
    await state.update_data({_STATE_KEY: None})


async def _accept(
    target: Message | CallbackQuery, session: AsyncSession, state: FSMContext, actor: Actor, pending: dict, text: str
) -> None:
    """Take one typed or tapped value: the next question of a new entry, or the saved change."""
    kind = str(pending["kind"])
    if pending.get("edit"):
        iid = str(pending["edit"])
        items = await edits.set_item_field(session, kind, actor.shop_id, iid, str(pending.get("field") or ""), text)
        await _clear(state)
        await _show(target, state, view_for(actor, kind, items, iid, notice=feedback.SAVED_WITH_ICON))
        return
    step = int(pending.get("step") or 0)
    steps = edits.KINDS[kind].steps
    field = steps[step][0]
    values = {**(pending.get("values") or {}), field: edits.clean_field(kind, field, text)}
    if step + 1 < len(steps):
        await _ask_new(target, state, actor, kind, step + 1, values)
        return
    items = await edits.add_item(session, kind, actor.shop_id, values)
    await _clear(state)
    await _show(target, state, list_view(actor, kind, items))


async def _quick_pick(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, actor: Actor, kind: str, value: str
) -> None:
    pending = (await state.get_data()).get(_STATE_KEY) or {}
    field = pending.get("field") or (
        edits.KINDS[kind].steps[int(pending.get("step") or 0)][0] if pending.get("kind") == kind else ""
    )
    if pending.get("kind") != kind or value not in QUICK_PICKS.get((kind, field), ()):
        raise ValueError(feedback.INVALID)
    await _accept(callback, session, state, actor, pending, value)


async def handle_message(message: Message, session: AsyncSession, state: FSMContext, actor: Actor) -> None:
    pending = (await state.get_data()).get(_STATE_KEY) or {}
    kind = pending.get("kind")
    text = (message.text or "").strip()
    if kind not in edits.KINDS:
        await state.set_state(None)
        return
    if kb.is_cancel_text(text):
        await delete_user_message(message)
        await _clear(state)
        items = await edits.list_items(session, kind, actor.shop_id)
        await _show(message, state, view_for(actor, kind, items, str(pending.get("edit") or "")))
        return
    try:
        await _accept(message, session, state, actor, pending, text)
    except ValueError as exc:
        await message.answer(domain_error_text(exc))


# --- Owner (platform destinations, main bot) ------------------------------------------------
_OWNER = Actor(audience="a", shop_id=None)


@owner_router.callback_query(F.data.startswith(f"{ROOT}:a:"))
async def owner_destinations(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    # The owner-principal middleware on this router already admitted the actor.
    await handle_callback(callback, session, state, _OWNER)


@owner_router.message(OwnerDestinationInput.value)
async def owner_destination_input(message: Message, session: AsyncSession, state: FSMContext) -> None:
    await handle_message(message, session, state, _OWNER)


# --- Shop (each shop's own destinations) ------------------------------------------------------
async def _shop_actor(
    session: AsyncSession, db_user: BotUser, *, is_reseller_bot: bool, reseller_owner_id: int | None
) -> Actor | None:
    shop_id = await shop_settings_shop_id(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    return Actor(audience="r", shop_id=shop_id) if shop_id else None


@shop_router.callback_query(F.data.startswith(f"{ROOT}:r:"))
async def shop_destinations(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    actor = await _shop_actor(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        await callback.answer(feedback.NO_SHOP_SETTINGS_ACCESS, show_alert=True)
        return
    await handle_callback(callback, session, state, actor)


@shop_router.message(ShopDestinationInput.value)
async def shop_destination_input(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    actor = await _shop_actor(session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        await state.clear()
        await message.answer(feedback.NO_SHOP_SETTINGS_ACCESS)
        return
    await handle_message(message, session, state, actor)
