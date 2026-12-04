"""Bot editor of the per-asset crypto rate rules (owner and shop settings).

One screen lists the shop's wallet assets with their mode; an asset's screen switches its mode,
edits its values and reads its API rate on demand. ``owner_router`` serves the platform owner on
the main bot, behind the owner-principal middleware; ``shop_router`` serves a shop owner for their
own shop only. The rules live in ``app.services.crypto_rate_rules``; these handlers parse, check
the actor, call it and render. Callback data: ``cre:<a|r>:<view>[:<asset>[:<arg>]]``.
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
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services import crypto_rate_rules as rules
from app.services import crypto_rates as cr
from app.services.crypto_rate_fetch import check_asset_now
from app.services.user_errors import domain_error_text
from app.services.users import clear_settings_cache, get_all_settings

owner_router = Router(name="crypto_rates_owner")
shop_router = Router(name="crypto_rates_shop")

ROOT = "cre"
ENTRY_LABEL = "💱 نرخ تبدیل هر ارز"
_SETTINGS_BACK = {"a": "adm:st:sub:pay:crypto_rate", "r": "res:st:sub:pay:crypto_rate"}
_WALLETS = {"a": "pde:a:w:l", "r": "pde:r:w:l"}
_CANCEL_CODES = {"a": "adm_set", "r": "rs_set"}
_STATE_KEY = "cre_edit"
_MODE_CODES = {"o": cr.MODE_OFF, "m": cr.MODE_MANUAL, "p": cr.MODE_API}
_FIELD_CODES = {"m": "manual", "p": "path", "u": "url", "d": "divisor", "g": "margin", "x": "decimals"}
_API_ONLY = frozenset({"path", "url", "divisor"})
TEST_FAILED = (
    "نرخی از API خوانده نشد، یا با نرخ قبلی بیش از ۲۵٪ فرق داشت. "
    "آدرس API، مسیر عدد و تقسیم‌کننده را بررسی کنید."
)
LIST_INTRO = (
    "برای هر ارزِ آدرس‌های ولت، مبلغ تومان با نرخ همان ارز تبدیل می‌شود. "
    "ولت‌های یک ارز در شبکه‌های مختلف نرخ مشترک دارند."
)


class OwnerRateInput(StatesGroup):
    value = State()


class ShopRateInput(StatesGroup):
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
        return ShopRateInput.value if self.audience == "r" else OwnerRateInput.value


def entry_button(*, for_reseller: bool) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=ENTRY_LABEL, callback_data=f"{ROOT}:{'r' if for_reseller else 'a'}:l")


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


async def _ui(session: AsyncSession, actor: Actor) -> dict[str, str]:
    clear_settings_cache(actor.shop_id)
    return await get_all_settings(session, reseller_id=actor.shop_id)


def _row_label(status: rules.AssetStatus) -> str:
    flag = " ⚠️" if status.problem else ""
    return f"{status.asset} · {status.mode_label}{flag}"


def list_view(actor: Actor, statuses: list[rules.AssetStatus]) -> tuple[str, InlineKeyboardMarkup]:
    rows = [[_button(_row_label(status), actor.data("i", status.asset))] for status in statuses]
    if not statuses:
        rows.append([_button("📋 آدرس‌های ولت", _WALLETS[actor.audience])])
    rows.append([kb.back_button(None, _SETTINGS_BACK[actor.audience])])
    body = LIST_INTRO if statuses else "هنوز آدرس ولتی ندارید؛ اول یک آدرس ولت اضافه کنید تا ارزش اینجا بیاید."
    return f"💱 <b>نرخ تبدیل هر ارز</b>\n{body}", InlineKeyboardMarkup(inline_keyboard=rows)


def _value_text(field: str, rule: cr.AssetRule, ui: dict[str, str]) -> str:
    value = getattr(rule, field)
    if value:
        return value
    if field == "decimals":
        return "خودکار"
    if field == "margin":
        return f"مشترک ({ui.get(cr.MARGIN_KEY) or '0'}٪)"
    if field == "divisor":
        return f"مشترک ({ui.get(cr.DIVISOR_KEY) or '1'})"
    if field == "url":
        return "آدرس مشترک"
    return "—"


def _status_lines(status: rules.AssetStatus) -> list[str]:
    lines = [f"حالت: {status.mode_label}"]
    if status.rate is not None:
        source = rules.rate_source_text(status)
        lines.append(f"نرخ فعلی: {cr.format_rate(status.rate)} تومان" + (f" ({source})" if source else ""))
        lines.append(f"نمونه: {status.sample_text}")
    if status.problem:
        lines.append(f"⚠️ {status.problem}")
    return lines


def item_view(actor: Actor, status: rules.AssetStatus, ui: dict[str, str]) -> tuple[str, InlineKeyboardMarkup]:
    asset, rule = status.asset, status.rule
    modes = [
        _button(("✅ " if rule.mode == mode else "") + rules.MODE_LABELS[mode], actor.data("m", asset, code))
        for code, mode in _MODE_CODES.items()
    ]
    rows = [modes]
    if rule.mode != cr.MODE_OFF:
        for code, field in _FIELD_CODES.items():
            if field in _API_ONLY and rule.mode != cr.MODE_API:
                continue
            label = rules.FIELD_LABELS[field]
            rows.append([_button(f"✏️ {label}: {_value_text(field, rule, ui)}", actor.data("f", asset, code))])
    if rule.mode == cr.MODE_API:
        rows.append([_button("🧪 خواندن نرخ از API", actor.data("t", asset))])
    rows.append([kb.back_button(None, actor.data("l"))])
    text = f"💱 <b>{html.escape(asset)}</b>\n" + html.escape("\n".join(_status_lines(status)))
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def _find(statuses: list[rules.AssetStatus], asset: str) -> rules.AssetStatus | None:
    return next((status for status in statuses if status.asset == asset), None)


async def _screen(session: AsyncSession, actor: Actor, asset: str = "") -> tuple[str, InlineKeyboardMarkup]:
    ui = await _ui(session, actor)
    statuses = rules.asset_statuses(ui, scope=actor.shop_id)
    status = _find(statuses, asset) if asset else None
    return item_view(actor, status, ui) if status else list_view(actor, statuses)


async def _show(callback: CallbackQuery, view: tuple[str, InlineKeyboardMarkup]) -> None:
    if callback.message:
        await safe_edit_text(callback.message, view[0], reply_markup=view[1])


async def _test_rate(session: AsyncSession, actor: Actor, asset: str) -> str:
    try:
        rate = await check_asset_now(await _ui(session, actor), scope=actor.shop_id, asset=asset)
    except cr.RateUnavailable as exc:
        raise ValueError(TEST_FAILED) from exc
    return f"✅ نرخ {asset}: {cr.format_rate(rate)} تومان"


async def _ask_field(callback: CallbackQuery, state: FSMContext, actor: Actor, asset: str, field: str) -> None:
    await state.update_data({_STATE_KEY: {"asset": asset, "field": field}})
    await ask_text(
        callback,
        state,
        prompt=f"💱 <b>{html.escape(asset)} · {html.escape(rules.FIELD_LABELS[field])}</b>\n{html.escape(rules.FIELD_PROMPTS[field])}",
        cancel_code=_CANCEL_CODES[actor.audience],
        fsm_state=actor.input_state,
        edit=True,
        return_to=actor.data("i", asset),
    )


async def _act(callback: CallbackQuery, session: AsyncSession, state: FSMContext, actor: Actor, parts: list[str]) -> bool:
    """Run a change or a prompt view; True when it answered the callback itself."""
    view, asset = parts[2], cr.normalize_asset(parts[3] if len(parts) > 3 else "") or ""
    arg = parts[4] if len(parts) > 4 else ""
    if view == "m" and arg in _MODE_CODES:
        await rules.set_mode(session, actor.shop_id, asset, _MODE_CODES[arg])
    elif view == "f" and arg in _FIELD_CODES:
        await callback.answer()
        await _ask_field(callback, state, actor, asset, _FIELD_CODES[arg])
        return True
    elif view == "t":
        await callback.answer(await _test_rate(session, actor, asset), show_alert=True)
        await _show(callback, await _screen(session, actor, asset))
        return True
    elif view not in {"l", "i"}:
        raise ValueError(feedback.INVALID)
    return False


async def handle_callback(callback: CallbackQuery, session: AsyncSession, state: FSMContext, actor: Actor) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) < 3:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    try:
        if await _act(callback, session, state, actor, parts):
            return
        asset = cr.normalize_asset(parts[3]) if len(parts) > 3 and parts[2] != "l" else None
        screen = await _screen(session, actor, asset or "")
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    await callback.answer()
    await _show(callback, screen)


async def handle_message(message: Message, session: AsyncSession, state: FSMContext, actor: Actor) -> None:
    pending = (await state.get_data()).get(_STATE_KEY) or {}
    asset, field = str(pending.get("asset") or ""), str(pending.get("field") or "")
    text = (message.text or "").strip()
    if field not in rules.EDITABLE_FIELDS or not asset:
        await state.set_state(None)
        return
    if kb.is_cancel_text(text):
        await delete_user_message(message)
        await state.set_state(None)
        view = await _screen(session, actor, asset)
        await finish_text_step(message, state, text=view[0], inline=view[1])
        return
    try:
        await rules.set_field(session, actor.shop_id, asset, field, text)
    except ValueError as exc:
        await message.answer(domain_error_text(exc))
        return
    await delete_user_message(message)
    await state.set_state(None)
    await state.update_data({_STATE_KEY: None})
    view = await _screen(session, actor, asset)
    await finish_text_step(message, state, text=f"{feedback.SAVED_WITH_ICON}\n{view[0]}", inline=view[1])


# --- Owner (platform rules, main bot) ---------------------------------------------------------
_OWNER = Actor(audience="a", shop_id=None)


@owner_router.callback_query(F.data.startswith(f"{ROOT}:a:"))
async def owner_rates(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    # The owner-principal middleware on this router already admitted the actor.
    await handle_callback(callback, session, state, _OWNER)


@owner_router.message(OwnerRateInput.value)
async def owner_rate_input(message: Message, session: AsyncSession, state: FSMContext) -> None:
    await handle_message(message, session, state, _OWNER)


# --- Shop (each shop's own rules) -------------------------------------------------------------
async def _shop_actor(
    session: AsyncSession, db_user: BotUser, *, is_reseller_bot: bool, reseller_owner_id: int | None
) -> Actor | None:
    shop_id = await shop_settings_shop_id(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    return Actor(audience="r", shop_id=shop_id) if shop_id else None


@shop_router.callback_query(F.data.startswith(f"{ROOT}:r:"))
async def shop_rates(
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


@shop_router.message(ShopRateInput.value)
async def shop_rate_input(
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
