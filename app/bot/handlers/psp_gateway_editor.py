"""Bot editor of the API payment gateways list (owner and shop settings › پرداخت › درگاه API).

The «درگاه API» button opens this list. A gateway is edited by tapping it; «➕ افزودن درگاه»
asks for the provider first and then only the fields that provider uses, the same as the web
form: its key, then for example the base address, the request method, the webhook secret or the
test mode. The gateway is saved as soon as its key arrives, switched off, and switched on once its
last question is answered, so the key never waits in the chat state.

``owner_router`` serves the platform owner on the main bot, behind the owner-principal
middleware; ``shop_router`` serves a shop owner for their own shop only. The rules live in
``app.services.psp_gateway_edits``. A credential is never shown: the screen says whether one is
saved, and the message that carried one is deleted from the chat at once.
Callback data: ``pge:<a|r>:<view>[:<id>[:<arg>]]``.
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
from app.bot.nav_input import CLEAR_ANSWER, QuickAnswer, ask_text, delete_user_message, finish_text_step
from app.bot.secret_fields import secret_state
from app.bot.soft_callback import is_tap
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services import psp_gateway_edits as edits
from app.services.psp_gateways import MAX_PSP_GATEWAYS, REQUEST_METHODS, PspGateway
from app.services.user_errors import domain_error_text

owner_router = Router(name="psp_gateways_owner")
shop_router = Router(name="psp_gateways_shop")

ROOT = "pge"
_PREFIX = {"a": "adm", "r": "res"}
_CANCEL_CODES = {"a": "adm_set", "r": "rs_set"}
_STATE_KEY = "pge_input"
# The payment section, and its «درگاه API» subsection with the method-wide settings.
PAY_SECTION = "st:sec:pay"
GENERAL_SUB = "st:sub:pay:psp"
SKIP = "-"
# l list, n add, N provider picked, z setup answer, i gateway, x/X delete, t edit a field,
# e state, s test mode, q request method, o order.
VIEWS = frozenset({"l", "n", "N", "z", "i", "x", "X", "t", "e", "s", "q", "o"})
# Typed fields by callback code: (field, button label).
TEXT_FIELDS: dict[str, tuple[str, str]] = {
    "n": ("name", "✏️ نام"),
    "k": ("key", "🔑 کلید"),
    "u": ("pay_url", "🌐 آدرس پایه"),
    "w": ("webhook_secret", "🔐 رمز وب‌هوک"),
}
_CODE_OF_FIELD = {field: code for code, (field, _label) in TEXT_FIELDS.items()}
SECRET_FIELDS = frozenset({"key", "webhook_secret"})
LIST_HINT = (
    "روی هر درگاه بزنید تا ویرایش شود. مشتری از درگاه‌های روشن یکی را انتخاب می‌کند؛ "
    "با یک درگاه روشن همان مستقیم باز می‌شود. ترتیب همین فهرست، ترتیب نمایش است."
)
EMPTY_LIST = "هنوز درگاهی ندارید. با «➕ افزودن درگاه» ارائه‌دهنده را انتخاب کنید و کلیدش را بفرستید."
PICK_PROVIDER = "ارائه‌دهندهٔ درگاه را انتخاب کنید:"
DELETE_CONFIRM = "⚠️ درگاه «{name}» حذف شود؟ پرداخت‌های باز آن هنوز بررسی می‌شوند، ولی مشتری دیگر آن را نمی‌بیند."
ADDED = "✅ درگاه «{name}» اضافه و روشن شد."
SECRET_HINT = "برای امنیت، پیام شما بلافاصله از چت پاک می‌شود."
PROMPTS = {
    "name": "نام درگاه را بفرستید؛ همان که مشتری روی دکمه می‌بیند.",
    "pay_url": "آدرس پایهٔ درگاه را بفرستید؛ با https:// شروع شود.",
    "webhook_secret": "رمز وب‌هوک درگاه را بفرستید.",
}
CHOICE_PROMPTS = {
    "request_method": "روش درخواست به درگاه را انتخاب کنید (اگر نمی‌دانید GET).",
    "sandbox": "درگاه در حالت واقعی کار کند یا آزمایشی؟ پرداخت آزمایشی پولی جابه‌جا نمی‌کند.",
}


class OwnerGatewayInput(StatesGroup):
    value = State()


class ShopGatewayInput(StatesGroup):
    value = State()


@dataclass(frozen=True, slots=True)
class Actor:
    """Who edits: the platform (``shop_id`` None) or one shop."""

    audience: str
    shop_id: int | None

    def data(self, view: str, *args: object) -> str:
        return ":".join([ROOT, self.audience, view, *(str(a) for a in args)])

    def settings(self, path: str) -> str:
        return f"{_PREFIX[self.audience]}:{path}"

    @property
    def input_state(self) -> State:
        return ShopGatewayInput.value if self.audience == "r" else OwnerGatewayInput.value


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


def _markup(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _label(gateway: PspGateway) -> str:
    provider = edits.short_label(gateway.provider)
    shown = gateway.name if gateway.name == provider else f"{gateway.name} · {provider}"
    return f"{'✅' if gateway.enabled else '⏸'} {shown}"


def list_view(actor: Actor, gateways: list[PspGateway]) -> tuple[str, InlineKeyboardMarkup]:
    rows = [[_button(_label(gateway), actor.data("i", gateway.id))] for gateway in gateways]
    if len(gateways) < MAX_PSP_GATEWAYS:
        rows.append([_button("➕ افزودن درگاه", actor.data("n"))])
    rows.append([_button("⚙️ تنظیمات درگاه API", actor.settings(GENERAL_SUB))])
    rows.append([kb.back_button(None, actor.settings(PAY_SECTION))])
    body = LIST_HINT if gateways else EMPTY_LIST
    return f"🏦 <b>درگاه‌های API</b>\n{body}", _markup(rows)


def provider_view(actor: Actor) -> tuple[str, InlineKeyboardMarkup]:
    buttons = [_button(label, actor.data("N", name)) for name, label in edits.PROVIDERS]
    rows = kb.pack_long_list(buttons)
    rows.append([kb.back_button(None, actor.data("l"))])
    return f"➕ <b>درگاه API تازه</b>\n{PICK_PROVIDER}", _markup(rows)


def _detail_lines(gateway: PspGateway, shop_id: int | None) -> list[str]:
    provider = gateway.provider
    lines = [f"ارائه‌دهنده: {html.escape(edits.provider_label(provider))}"]
    if edits.needs_key(provider):
        lines.append(f"{edits.key_label(provider)}: {secret_state(gateway.merchant_id)}")
    if edits.uses("pay_url", provider):
        lines.append(f"آدرس پایه: <code>{html.escape(gateway.pay_url or '—')}</code>")
    if edits.uses("request_method", provider):
        lines.append(f"روش درخواست: {gateway.request_method}")
    if edits.uses("webhook_secret", provider):
        lines.append(f"رمز وب‌هوک: {secret_state(gateway.webhook_secret)}")
    if edits.uses("sandbox", provider):
        lines.append(f"حالت: {'آزمایشی 🧪' if gateway.sandbox else 'واقعی'}")
    lines.append(f"وضعیت: {'روشن ✅' if gateway.enabled else 'خاموش ⏸'}")
    url, hint = edits.webhook_address(provider, shop_id)
    if url:
        lines.append(f"آدرس وب‌هوک (در پنل درگاه ثبت کنید):\n<code>{html.escape(url)}</code>")
    elif hint:
        lines.append(f"آدرس وب‌هوک: {html.escape(hint)}")
    note = edits.provider_note(provider)
    if note:
        lines.append(f"\nℹ️ {html.escape(note)}")
    return lines


def _field_rows(actor: Actor, gateway: PspGateway) -> list[list[InlineKeyboardButton]]:
    gid, provider = gateway.id, gateway.provider
    typed = [_button(TEXT_FIELDS["n"][1], actor.data("t", gid, "n"))]
    if edits.needs_key(provider):
        typed.append(_button(f"🔑 {edits.key_label(provider)}", actor.data("t", gid, "k")))
    typed.extend(
        _button(TEXT_FIELDS[code][1], actor.data("t", gid, code))
        for code in ("u", "w")
        if edits.uses(TEXT_FIELDS[code][0], provider)
    )
    rows = kb.pack_long_list(typed)
    if edits.uses("request_method", provider):
        rows.append([
            _button(f"{'✅ ' if gateway.request_method == method else ''}{method}", actor.data("q", gid, method))
            for method in REQUEST_METHODS
        ])
    if edits.uses("sandbox", provider):
        target = "0" if gateway.sandbox else "1"
        rows.append([_button("🧪 حالت آزمایشی: روشن" if gateway.sandbox else "🧪 حالت آزمایشی: خاموش", actor.data("s", gid, target))])
    return rows


def item_view(actor: Actor, gateway: PspGateway, *, count: int, notice: str = "") -> tuple[str, InlineKeyboardMarkup]:
    gid = gateway.id
    rows = [[_button("⏸ خاموش کن" if gateway.enabled else "▶️ روشن کن", actor.data("e", gid, "0" if gateway.enabled else "1"))]]
    rows += _field_rows(actor, gateway)
    if count > 1:
        rows.append([_button("⬆️ بالاتر", actor.data("o", gid, "u")), _button("⬇️ پایین‌تر", actor.data("o", gid, "d"))])
    rows.append([_button("🗑 حذف", actor.data("x", gid))])
    rows.append([kb.back_button(None, actor.data("l"))])
    head = f"{html.escape(notice)}\n\n" if notice else ""
    title = f"🏦 <b>{html.escape(gateway.name)}</b>"
    return f"{head}{title}\n" + "\n".join(_detail_lines(gateway, actor.shop_id)), _markup(rows)


def confirm_view(actor: Actor, gateway: PspGateway) -> tuple[str, InlineKeyboardMarkup]:
    rows = [[_button("🗑 بله، حذف شود", actor.data("X", gateway.id))], [kb.back_button(None, actor.data("i", gateway.id))]]
    return DELETE_CONFIRM.format(name=html.escape(gateway.name)), _markup(rows)


def setup_choice_view(actor: Actor, gateway: PspGateway, field: str) -> tuple[str, InlineKeyboardMarkup]:
    """A button question of a new gateway's setup (request method or test mode)."""
    gid = gateway.id
    if field == "request_method":
        rows = [[_button(method, actor.data("z", gid, method)) for method in REQUEST_METHODS]]
    else:
        rows = [[_button("واقعی", actor.data("z", gid, "0")), _button("🧪 آزمایشی", actor.data("z", gid, "1"))]]
    rows.append([kb.back_button(None, actor.data("l"))])
    return f"➕ <b>{html.escape(gateway.name)}</b>\n{CHOICE_PROMPTS[field]}", _markup(rows)


def view_for(actor: Actor, gateways: list[PspGateway], gid: str, *, notice: str = "") -> tuple[str, InlineKeyboardMarkup]:
    gateway = edits.find_gateway(gateways, gid)
    if gateway is None:
        return list_view(actor, gateways)
    return item_view(actor, gateway, count=len(gateways), notice=notice)


def _prompt(field: str, provider: str, *, new: bool) -> str:
    if field == "key":
        text = f"{edits.key_label(provider)} درگاه {edits.provider_label(provider)} را بفرستید."
        note = edits.provider_note(provider)
        if note:
            text += f"\n\nℹ️ {note}"
    else:
        text = PROMPTS[field]
        if field == "webhook_secret" and not edits.webhook_is_required(provider):
            text += " اختیاری است؛ «رد کردن» را بزنید." if new else " برای پاک کردن «🗑 پاک کردن» را بزنید."
    if field in SECRET_FIELDS:
        text += f"\n{SECRET_HINT}"
    return html.escape(text)


async def _ask(
    target: Message | CallbackQuery,
    state: FSMContext,
    actor: Actor,
    *,
    pending: dict,
    prompt: str,
    back: str,
    skip: str | None = None,
    quick: tuple[QuickAnswer, ...] = (),
) -> None:
    await state.update_data({_STATE_KEY: pending})
    extra = _markup([[_button("⏭ رد کردن", skip)]]) if skip else None
    await ask_text(
        target,
        state,
        prompt=f"🏦 <b>درگاه API</b>\n{prompt}",
        cancel_code=_CANCEL_CODES[actor.audience],
        fsm_state=actor.input_state,
        extra_inline=extra,
        edit=is_tap(target),
        return_to=back,
        quick=quick,
    )


async def _clear(state: FSMContext) -> None:
    await state.set_state(None)
    await state.update_data({_STATE_KEY: None})


async def _show(target: Message | CallbackQuery, state: FSMContext, view: tuple[str, InlineKeyboardMarkup]) -> None:
    if is_tap(target):
        if target.message:
            await safe_edit_text(target.message, view[0], reply_markup=view[1])
        return
    await finish_text_step(target, state, text=view[0], inline=view[1])


async def continue_setup(
    target: Message | CallbackQuery, session: AsyncSession, state: FSMContext, actor: Actor, gid: str, remaining: list[str]
) -> None:
    """Ask the next question of a new gateway, or switch it on once none is left."""
    gateways = await edits.list_gateways(session, actor.shop_id)
    gateway = edits.find_gateway(gateways, gid)
    if gateway is None:
        await _clear(state)
        await _show(target, state, list_view(actor, gateways))
        return
    if not remaining:
        await _clear(state)
        if not gateway.enabled:
            gateways = await edits.set_flag(session, actor.shop_id, gid, "enabled", on=True)
        await _show(target, state, view_for(actor, gateways, gid, notice=ADDED.format(name=gateway.name)))
        return
    field = remaining[0]
    pending = {"gid": gid, "setup": remaining}
    if field in CHOICE_PROMPTS:
        await state.set_state(None)
        await state.update_data({_STATE_KEY: pending})
        await _show(target, state, setup_choice_view(actor, gateway, field))
        return
    optional = field == "webhook_secret" and not edits.webhook_is_required(gateway.provider)
    await _ask(
        target, state, actor, pending=pending, prompt=_prompt(field, gateway.provider, new=True),
        back=actor.data("l"), skip=actor.data("z", gid, SKIP) if optional else None,
    )


async def _start_add(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, actor: Actor, provider: str
) -> tuple[str, InlineKeyboardMarkup] | None:
    provider = edits.clean_provider(provider)
    if edits.needs_key(provider):
        await _ask(callback, state, actor, pending={"add": provider}, prompt=_prompt("key", provider, new=True), back=actor.data("n"))
        return None
    remaining = list(edits.setup_fields(provider))
    _gateways, gid = await edits.add_gateway(session, actor.shop_id, provider=provider, key=None, enabled=not remaining)
    await continue_setup(callback, session, state, actor, gid, remaining)
    return None


async def _may_skip_webhook(session: AsyncSession, actor: Actor, gid: str) -> bool:
    gateway = edits.find_gateway(await edits.list_gateways(session, actor.shop_id), gid)
    return gateway is not None and not edits.webhook_is_required(gateway.provider)


async def _setup_answer(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, actor: Actor, gid: str, answer: str
) -> tuple[str, InlineKeyboardMarkup] | None:
    """A tapped answer of a new gateway's setup: a method, a test-mode choice, or «رد کردن»."""
    pending = (await state.get_data()).get(_STATE_KEY) or {}
    remaining = list(pending.get("setup") or [])
    if pending.get("gid") != gid or not remaining:
        return list_view(actor, await edits.list_gateways(session, actor.shop_id))
    field = remaining[0]
    if field == "request_method":
        await edits.set_request_method(session, actor.shop_id, gid, answer)
    elif field == "sandbox" and answer in {"0", "1"}:
        await edits.set_flag(session, actor.shop_id, gid, "sandbox", on=answer == "1")
    elif not (field == "webhook_secret" and answer == SKIP and await _may_skip_webhook(session, actor, gid)):
        raise ValueError(feedback.INVALID)
    await continue_setup(callback, session, state, actor, gid, remaining[1:])
    return None


async def _change(session: AsyncSession, actor: Actor, view: str, gid: str, arg: str) -> list[PspGateway]:
    shop_id = actor.shop_id
    if view == "e" and arg in {"0", "1"}:
        return await edits.set_flag(session, shop_id, gid, "enabled", on=arg == "1")
    if view == "s" and arg in {"0", "1"}:
        return await edits.set_flag(session, shop_id, gid, "sandbox", on=arg == "1")
    if view == "q":
        return await edits.set_request_method(session, shop_id, gid, arg)
    if view == "o":
        return await edits.move_gateway(session, shop_id, gid, up=arg == "u")
    if view == "X":
        return await edits.delete_gateway(session, shop_id, gid)
    raise ValueError(feedback.INVALID)


async def _ask_field(
    callback: CallbackQuery, state: FSMContext, actor: Actor, gateway: PspGateway, code: str
) -> None:
    field = TEXT_FIELDS[code][0]
    clearable = field == "webhook_secret" and not edits.webhook_is_required(gateway.provider)
    await _ask(
        callback, state, actor, pending={"gid": gateway.id, "field": field},
        prompt=_prompt(field, gateway.provider, new=False), back=actor.data("i", gateway.id),
        quick=(CLEAR_ANSWER,) if clearable else (),
    )


async def _screen(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, actor: Actor, parts: list[str]
) -> tuple[str, InlineKeyboardMarkup] | None:
    """The screen a callback leads to; None when the callback drew its own screen."""
    view = parts[2]
    gid = parts[3] if len(parts) > 3 else ""
    arg = parts[4] if len(parts) > 4 else ""
    if view not in VIEWS:
        raise ValueError(feedback.INVALID)
    if view == "N":
        return await _start_add(callback, session, state, actor, gid)
    if view == "z":
        return await _setup_answer(callback, session, state, actor, gid, arg)
    gateways = await edits.list_gateways(session, actor.shop_id)
    if view == "l":
        return list_view(actor, gateways)
    if view == "n":
        if len(gateways) >= MAX_PSP_GATEWAYS:
            raise ValueError(edits.FULL_LIST)
        return provider_view(actor)
    gateway = edits.find_gateway(gateways, gid)
    if gateway is None:
        return list_view(actor, gateways)
    if view == "i":
        return view_for(actor, gateways, gid)
    if view == "x":
        return confirm_view(actor, gateway)
    if view == "t" and arg in TEXT_FIELDS:
        await _ask_field(callback, state, actor, gateway, arg)
        return None
    gateways = await _change(session, actor, view, gid, arg)
    return list_view(actor, gateways) if view == "X" else view_for(actor, gateways, gid)


async def handle_callback(callback: CallbackQuery, session: AsyncSession, state: FSMContext, actor: Actor) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) < 3:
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


async def _save_typed(
    message: Message, session: AsyncSession, state: FSMContext, actor: Actor, pending: dict, text: str
) -> None:
    """Store a typed value and show what comes next; ``ValueError`` carries the Persian message."""
    if pending.get("add"):
        provider = str(pending["add"])
        remaining = list(edits.setup_fields(provider))
        _gateways, gid = await edits.add_gateway(session, actor.shop_id, provider=provider, key=text, enabled=not remaining)
        await continue_setup(message, session, state, actor, gid, remaining)
        return
    gid = str(pending.get("gid") or "")
    remaining = list(pending.get("setup") or [])
    field = remaining[0] if remaining else str(pending.get("field") or "")
    if field not in _CODE_OF_FIELD:
        raise ValueError(feedback.INVALID)
    gateways = await edits.set_text_field(session, actor.shop_id, gid, field, text)
    if remaining:
        await continue_setup(message, session, state, actor, gid, remaining[1:])
        return
    await _clear(state)
    await _show(message, state, view_for(actor, gateways, gid, notice=feedback.SAVED_WITH_ICON))


def _carries_secret(pending: dict) -> bool:
    if pending.get("add"):
        return True
    remaining = pending.get("setup") or []
    field = remaining[0] if remaining else pending.get("field")
    return field in SECRET_FIELDS


async def handle_message(message: Message, session: AsyncSession, state: FSMContext, actor: Actor) -> None:
    pending = (await state.get_data()).get(_STATE_KEY) or {}
    text = (message.text or "").strip()
    cancelled = kb.is_cancel_text(text) or not pending
    if cancelled or _carries_secret(pending):
        # A credential never stays in the chat, whether it is accepted or not.
        await delete_user_message(message)
    if cancelled:
        await _clear(state)
        await _show(message, state, list_view(actor, await edits.list_gateways(session, actor.shop_id)))
        return
    try:
        await _save_typed(message, session, state, actor, pending, text)
    except ValueError as exc:
        await message.answer(domain_error_text(exc))


# --- Owner (platform gateways, main bot) ------------------------------------------------------
_OWNER = Actor(audience="a", shop_id=None)


@owner_router.callback_query(F.data.startswith(f"{ROOT}:a:"))
async def owner_gateways(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    # The owner-principal middleware on this router already admitted the actor.
    await handle_callback(callback, session, state, _OWNER)


@owner_router.message(OwnerGatewayInput.value)
async def owner_gateway_input(message: Message, session: AsyncSession, state: FSMContext) -> None:
    await handle_message(message, session, state, _OWNER)


# --- Shop (each shop's own gateways) ----------------------------------------------------------
async def _shop_actor(
    session: AsyncSession, db_user: BotUser, *, is_reseller_bot: bool, reseller_owner_id: int | None
) -> Actor | None:
    shop_id = await shop_settings_shop_id(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    return Actor(audience="r", shop_id=shop_id) if shop_id else None


@shop_router.callback_query(F.data.startswith(f"{ROOT}:r:"))
async def shop_gateways(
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


@shop_router.message(ShopGatewayInput.value)
async def shop_gateway_input(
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
