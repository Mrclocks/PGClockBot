"""Bot editor of the API payment gateways list (owner and shop settings › پرداخت › درگاه API).

``owner_router`` serves the platform owner on the main bot, behind the owner-principal
middleware; ``shop_router`` serves a shop owner for their own shop only. The rules live in
``app.services.psp_gateway_edits``; these handlers parse, check the actor, call it and render.
A credential is never shown: the screen says whether one is saved, and the message that carried
a new one is deleted from the chat at once. Callback data: ``pge:<a|r>:<view>[:<id>[:<arg>]]``.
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
from app.bot.nav_input import ask_text, delete_user_message, finish_text_step
from app.bot.secret_fields import secret_state
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services import psp_gateway_edits as edits
from app.services.psp_gateways import MAX_PSP_GATEWAYS, PROVIDERS, PspGateway
from app.services.user_errors import domain_error_text

owner_router = Router(name="psp_gateways_owner")
shop_router = Router(name="psp_gateways_shop")

ROOT = "pge"
_SETTINGS_BACK = {"a": "adm:st:sub:pay:psp", "r": "res:st:sub:pay:psp"}
_CANCEL_CODES = {"a": "adm_set", "r": "rs_set"}
_STATE_KEY = "pge_input"
# Typed fields by their short callback code: (field, label, prompt).
TEXT_FIELDS: dict[str, tuple[str, str, str]] = {
    "n": ("name", "نام", "نام درگاه را بفرستید (همان که مشتری روی دکمه می‌بیند)."),
    "m": ("merchant_id", "مرچنت / کلید API", "مرچنت یا کلید API درگاه را بفرستید."),
    "u": ("pay_url", "آدرس پایه", "آدرس پایهٔ درگاه را بفرستید (با https://)؛ برای خالی کردن «-» بفرستید."),
    "w": ("webhook_secret", "رمز وب‌هوک", "رمز وب‌هوک درگاه را بفرستید؛ برای پاک کردن «-» بفرستید."),
}
DELETE_CONFIRM = "⚠️ درگاه «{name}» حذف شود؟ پرداخت‌های باز آن هنوز بررسی می‌شوند، ولی مشتری دیگر آن را نمی‌بیند."
LIST_HINT = (
    "مشتری از درگاه‌های روشن یکی را انتخاب می‌کند؛ با یک درگاه روشن، همان مستقیم باز می‌شود. "
    "ترتیب همین فهرست، ترتیب نمایش است."
)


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

    @property
    def input_state(self) -> State:
        return ShopGatewayInput.value if self.audience == "r" else OwnerGatewayInput.value


def entry_button(*, for_reseller: bool) -> InlineKeyboardButton:
    """The list button of the «درگاه API» settings subsection."""
    return InlineKeyboardButton(text="📋 درگاه‌های API", callback_data=f"{ROOT}:{'r' if for_reseller else 'a'}:l")


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


def _label(gateway: PspGateway) -> str:
    return f"{'' if gateway.enabled else '⏸ '}🏦 {gateway.name} ({gateway.provider})"


def list_view(actor: Actor, gateways: list[PspGateway]) -> tuple[str, InlineKeyboardMarkup]:
    rows = [[_button(_label(gateway), actor.data("i", gateway.id))] for gateway in gateways]
    if len(gateways) < MAX_PSP_GATEWAYS:
        rows.append([_button("➕ افزودن درگاه", actor.data("n"))])
    rows.append([kb.back_button(None, _SETTINGS_BACK[actor.audience])])
    return f"📋 <b>درگاه‌های API</b>\n{LIST_HINT}", InlineKeyboardMarkup(inline_keyboard=rows)


def _details(gateway: PspGateway) -> str:
    lines = [
        f"ارائه‌دهنده: <code>{html.escape(gateway.provider)}</code>",
        f"مرچنت / کلید API: {secret_state(gateway.merchant_id)}",
        f"آدرس پایه: <code>{html.escape(gateway.pay_url or '—')}</code>",
        f"روش درخواست: {gateway.request_method}",
        f"سندباکس: {'روشن' if gateway.sandbox else 'خاموش'}",
    ]
    if gateway.provider in edits.WEBHOOK_PROVIDERS:
        lines.append(f"رمز وب‌هوک: {secret_state(gateway.webhook_secret)}")
    lines.append(f"وضعیت: {'فعال ✅' if gateway.enabled else 'خاموش ⏸'}")
    return "\n".join(lines)


def item_view(actor: Actor, gateway: PspGateway) -> tuple[str, InlineKeyboardMarkup]:
    gid = gateway.id
    rows = [
        [_button("⏸ خاموش کن" if gateway.enabled else "▶️ روشن کن", actor.data("e", gid))],
        [_button("✏️ نام", actor.data("t", gid, "n")), _button("🏷 ارائه‌دهنده", actor.data("P", gid))],
        [_button("🔑 مرچنت / کلید API", actor.data("t", gid, "m")), _button("🌐 آدرس پایه", actor.data("t", gid, "u"))],
        [
            _button(f"روش: {gateway.request_method}", actor.data("q", gid)),
            _button(f"{'✅' if gateway.sandbox else '⬜️'} سندباکس", actor.data("s", gid)),
        ],
    ]
    if gateway.provider in edits.WEBHOOK_PROVIDERS:
        rows.append([_button("🔐 رمز وب‌هوک", actor.data("t", gid, "w"))])
    rows.append([_button("⬆️ بالاتر", actor.data("o", gid, "u")), _button("⬇️ پایین‌تر", actor.data("o", gid, "d"))])
    rows.append([_button("🗑 حذف", actor.data("x", gid))])
    rows.append([kb.back_button(None, actor.data("l"))])
    title = f"🏦 <b>{html.escape(gateway.name)}</b>"
    return f"{title}\n{_details(gateway)}", InlineKeyboardMarkup(inline_keyboard=rows)


def provider_view(actor: Actor, *, gateway_id: str | None, current: str = "") -> tuple[str, InlineKeyboardMarkup]:
    """Provider choices; ``gateway_id`` None is the step of a new gateway."""
    buttons = [
        _button(
            f"{'✅ ' if name == current else ''}{name}",
            actor.data("p", gateway_id, name) if gateway_id else actor.data("N", name),
        )
        for name in PROVIDERS
    ]
    rows = kb.pack_long_list(buttons)
    rows.append([kb.back_button(None, actor.data("i", gateway_id) if gateway_id else actor.data("l"))])
    return "🏷 <b>ارائه‌دهندهٔ درگاه</b>\nیکی را انتخاب کنید:", InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_view(actor: Actor, gateway: PspGateway) -> tuple[str, InlineKeyboardMarkup]:
    rows = [
        [_button("🗑 بله، حذف شود", actor.data("X", gateway.id))],
        [kb.back_button(None, actor.data("i", gateway.id))],
    ]
    return DELETE_CONFIRM.format(name=html.escape(gateway.name)), InlineKeyboardMarkup(inline_keyboard=rows)


def _item_or_list(actor: Actor, gateways: list[PspGateway], gid: str) -> tuple[str, InlineKeyboardMarkup]:
    gateway = edits.find_gateway(gateways, gid)
    return item_view(actor, gateway) if gateway else list_view(actor, gateways)


async def _show(callback: CallbackQuery, view: tuple[str, InlineKeyboardMarkup]) -> None:
    if callback.message:
        await safe_edit_text(callback.message, view[0], reply_markup=view[1])


async def _ask(callback: CallbackQuery, state: FSMContext, actor: Actor, pending: dict, prompt: str, back: str) -> None:
    await state.update_data({_STATE_KEY: pending})
    await ask_text(
        callback,
        state,
        prompt=f"🏦 <b>درگاه API</b>\n{html.escape(prompt)}",
        cancel_code=_CANCEL_CODES[actor.audience],
        fsm_state=actor.input_state,
        edit=True,
        return_to=back,
    )


async def _apply(session: AsyncSession, actor: Actor, view: str, gid: str, arg: str) -> list[PspGateway]:
    if view == "e":
        return await edits.toggle_flag(session, actor.shop_id, gid, "enabled")
    if view == "s":
        return await edits.toggle_flag(session, actor.shop_id, gid, "sandbox")
    if view == "q":
        return await edits.cycle_request_method(session, actor.shop_id, gid)
    if view == "o":
        return await edits.move_gateway(session, actor.shop_id, gid, up=arg == "u")
    if view == "p":
        return await edits.set_provider(session, actor.shop_id, gid, arg)
    return await edits.delete_gateway(session, actor.shop_id, gid)


async def _screen(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, actor: Actor, parts: list[str]
) -> tuple[str, InlineKeyboardMarkup] | None:
    """The screen a callback leads to; None when it opened a text prompt instead."""
    view = parts[2]
    gid = parts[3] if len(parts) > 3 else ""
    arg = parts[4] if len(parts) > 4 else ""
    gateways = await edits.list_gateways(session, actor.shop_id)
    if view == "l":
        return list_view(actor, gateways)
    if view in {"i", "x", "P", "t"} and edits.find_gateway(gateways, gid) is None:
        return list_view(actor, gateways)
    if view == "i":
        return _item_or_list(actor, gateways, gid)
    if view == "x":
        return confirm_view(actor, edits.find_gateway(gateways, gid))
    if view == "P":
        return provider_view(actor, gateway_id=gid, current=edits.find_gateway(gateways, gid).provider)
    if view in {"e", "s", "q", "o", "p", "X"}:
        gateways = await _apply(session, actor, view, gid, arg)
        return list_view(actor, gateways) if view == "X" else _item_or_list(actor, gateways, gid)
    if view == "t" and arg in TEXT_FIELDS:
        await _ask(callback, state, actor, {"gid": gid, "field": arg}, TEXT_FIELDS[arg][2], actor.data("i", gid))
        return None
    if view == "n":
        if len(gateways) >= MAX_PSP_GATEWAYS:
            raise ValueError(edits.FULL_LIST)
        await _ask(callback, state, actor, {"new": "name"}, TEXT_FIELDS["n"][2], actor.data("l"))
        return None
    if view == "N":
        pending = (await state.get_data()).get(_STATE_KEY) or {}
        if pending.get("new") != "provider":
            return list_view(actor, gateways)
        edits.clean_provider(gid)
        prompt = TEXT_FIELDS["m"][2]
        await _ask(callback, state, actor, {**pending, "new": "merchant", "provider": gid}, prompt, actor.data("l"))
        return None
    raise ValueError(feedback.INVALID)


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
    if screen is None:
        await callback.answer()
        return
    await callback.answer()
    await _show(callback, screen)


async def _save_typed(
    session: AsyncSession, state: FSMContext, actor: Actor, pending: dict, text: str
) -> tuple[str, InlineKeyboardMarkup] | None:
    """Store a typed value; None when the next step of a new gateway was asked instead."""
    step = pending.get("new")
    if step == "name":
        await state.update_data({_STATE_KEY: {"new": "provider", "name": edits.clean_name(text)}})
        await state.set_state(None)
        return provider_view(actor, gateway_id=None)
    if step == "merchant":
        gateways, gid = await edits.add_gateway(
            session, actor.shop_id, name=pending.get("name") or "", provider=pending.get("provider") or "",
            merchant_id=text,
        )
        return _item_or_list(actor, gateways, gid)
    code = pending.get("field")
    if code not in TEXT_FIELDS:
        raise ValueError(feedback.INVALID)
    gid = str(pending.get("gid") or "")
    gateways = await edits.set_text_field(session, actor.shop_id, gid, TEXT_FIELDS[code][0], text)
    return _item_or_list(actor, gateways, gid)


def _carries_secret(pending: dict) -> bool:
    return pending.get("new") == "merchant" or TEXT_FIELDS.get(pending.get("field") or "", ("",))[0] in edits.SECRET_FIELDS


async def handle_message(message: Message, session: AsyncSession, state: FSMContext, actor: Actor) -> None:
    pending = (await state.get_data()).get(_STATE_KEY) or {}
    text = (message.text or "").strip()
    cancelled = kb.is_cancel_text(text) or not pending
    if cancelled or _carries_secret(pending):
        # A credential never stays in the chat, whether it is accepted or not.
        await delete_user_message(message)
    if cancelled:
        await state.set_state(None)
        await state.update_data({_STATE_KEY: None})
        view = list_view(actor, await edits.list_gateways(session, actor.shop_id))
        await finish_text_step(message, state, text=view[0], inline=view[1])
        return
    try:
        view = await _save_typed(session, state, actor, pending, text)
    except ValueError as exc:
        await message.answer(domain_error_text(exc))
        return
    if pending.get("new") == "name":
        await finish_text_step(message, state, text=view[0], inline=view[1])
        return
    await state.set_state(None)
    await state.update_data({_STATE_KEY: None})
    await finish_text_step(message, state, text=f"{feedback.SAVED_WITH_ICON}\n{view[0]}", inline=view[1])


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
