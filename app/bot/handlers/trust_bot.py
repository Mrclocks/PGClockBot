"""Customer trust in the bot (web «اعتماد مشتریان»): the list, one customer's history, and the changes.

Seeing needs ``payments`` and every change needs ``trust_adjust``, checked again on each tap. The shop comes
from the bot the update arrived on, never from callback data, and the rules live in
``app.services.customer_trust``. A change asks for a reason first (``action_reason``).

Callback data: ``trs:l:<level|all>:<page>`` list, ``trs:v:<user>`` customer, ``trs:g:<user>:<event>`` one event,
``trs:R:<user>:<event>`` undo it, ``trs:F:<user>:<payment>`` record its receipt as fake, ``trs:a:<user>`` pick a
change and ``trs:A:<user>:<signed points>`` apply it.
"""

from __future__ import annotations

import hashlib
import html
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.admin_menu_entries import USERS_HUB_CALLBACK
from app.bot.feature_actor import FeatureActor, feature_actor
from app.bot.form_wizard import BotContext
from app.bot.handlers.action_reason import ask_reason, take_reason
from app.bot.nav_inline import with_inline_back
from app.bot.tg_utils import safe_edit_text
from app.bot.trust_entries import TRUST_LIST_CALLBACK, TRUST_ROOT
from app.db.models import BotUser, CustomerTrustEvent
from app.services import bot_feedback_texts as feedback
from app.services import customer_trust as trust
from app.services.authz import authz_from_staff, can_shop
from app.services.date_display import format_date
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_message, info_block, kv_line
from app.services.numbers import to_fa_digits
from app.services.receipt_reject_reasons import reasons_shop
from app.services.shop_manual_adjust import ManualAdjustError, parse_reason
from app.services.staff_audit import StaffActor, actor_from_staff
from app.services.trust_limits import block_after_fakes
from app.services.users import get_all_settings

router = Router(name="trust_bot")

ID = r"\d{1,10}"
PAGE_SIZE = 8
HISTORY_SHOWN = 8
ADJUST_CHOICES = (5, 10, 20, 30)
SHOP_BACK = "nv:res:grp:customers"
SHOP_ACTION = "res_trust"
TITLE = "🛡 اعتماد مشتریان"
BLOCKED_TOO = "رسید جعلی ثبت شد و مشتری طبق تنظیمات شما مسدود شد"


def _can_change(actor: FeatureActor) -> bool:
    return can_shop(authz_from_staff(actor.staff), trust.ADJUST_PERMISSION)


def _customer_callback(actor: FeatureActor, user_id: int) -> str:
    return f"adm:users:view:{user_id}" if actor.shop_id is None else f"res:user:{user_id}"


def _staff_actor(actor: FeatureActor) -> StaffActor:
    return actor_from_staff(actor.staff, shop_id=actor.shop_id)


async def _actor(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, *, is_reseller_bot: bool, reseller_owner_id: int | None
) -> FeatureActor | None:
    """Who acts and in which shop, or ``None`` after telling them they may not."""
    actor = await feature_actor(
        session, BotContext(db_user, is_reseller_bot, reseller_owner_id),
        permission=trust.VIEW_PERMISSION, scope=reasons_shop, shop_action=SHOP_ACTION,
    )
    if actor is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
    return actor


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


async def _show(callback: CallbackQuery, session: AsyncSession, text: str, rows: list, back: str) -> None:
    markup = with_inline_back(InlineKeyboardMarkup(inline_keyboard=rows), await get_all_settings(session), back)
    if callback.message:
        await safe_edit_text(callback.message, text, reply_markup=markup)


def _name(user: BotUser) -> str:
    return user.full_name or user.username or str(user.telegram_id)


def _signed(points: int) -> str:
    return f"\u200e{'+' if points > 0 else '−'}{to_fa_digits(abs(points))}"


# ---- list ----

def _level_buttons(counts: dict[str, int], chosen: str) -> list[list[InlineKeyboardButton]]:
    buttons = [
        _button(
            f"{'✅ ' if level == chosen else ''}{trust.LEVEL_ICONS[level]} {label} ({to_fa_digits(counts[level])})",
            f"{TRUST_ROOT}:l:{'all' if level == chosen else level}:1",
        )
        for level, label in reversed(trust.LEVEL_LABELS.items())
    ]
    return [buttons[:2], buttons[2:]]


@router.callback_query(F.data.regexp(rf"^{TRUST_ROOT}:l:[a-z]{{1,12}}:\d{{1,4}}$"))
async def show_list(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await _actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    await callback.answer()
    _root, _view, level, raw_page = callback.data.split(":")
    page = max(1, int(raw_page))
    found, total = await trust.list_customers(session, actor.shop_id, level=level, page=page, page_size=PAGE_SIZE)
    rows = _level_buttons(await trust.level_counts(session, actor.shop_id), level)
    rows += [
        [_button(f"{trust.LEVEL_ICONS[row.trust.level]} {to_fa_digits(row.trust.score)} · {_name(row.user)}",
                 f"{TRUST_ROOT}:v:{row.user.id}")]
        for row in found
    ]
    pages = [
        _button(label, f"{TRUST_ROOT}:l:{level}:{number}")
        for label, number, exists in (("◀️ قبلی", page - 1, page > 1), ("بعدی ▶️", page + 1, page * PAGE_SIZE < total))
        if exists
    ]
    if pages:
        rows.append(pages)
    body = (
        "مشتری‌ها از کم‌اعتمادترین چیده شده‌اند؛ یکی را باز کنید."
        if found else "مشتری‌ای در این فهرست نیست. با رد یا تأیید رسید، مشتری‌ها اینجا می‌آیند."
    )
    await _show(callback, session, format_message(TITLE, body), rows, USERS_HUB_CALLBACK if actor.shop_id is None else SHOP_BACK)


# ---- one customer ----

def _state_text(event: CustomerTrustEvent, now: datetime) -> str:
    if event.reversed_at:
        return "برگردانده شد"
    if event.expires_at and event.expires_at <= now:
        return "مهلت تمام"
    return f"تا {format_date(event.expires_at)}" if event.expires_at else "همیشگی"


def _customer_text(user: BotUser, standing: trust.Trust, elsewhere: int, *, has_events: bool) -> str:
    lines = [
        kv_line("👤", "مشتری", html.escape(_name(user))),
        kv_line(trust.LEVEL_ICONS[standing.level], "امتیاز", f"{to_fa_digits(standing.score)} از ۱۰۰ ({standing.label})"),
        kv_line("❌", "رسید ردشده", to_fa_digits(standing.rejections)),
        kv_line("⚠️", "رسید جعلی", to_fa_digits(standing.fakes)),
    ]
    if elsewhere:
        lines.append(kv_line("🏪", "رسید جعلی در فروشگاه‌های دیگر", to_fa_digits(elsewhere)))
    tail = "سابقه در دکمه‌های پایین است." if has_events else "هنوز موردی ثبت نشده است."
    return format_message("🛡 اعتماد مشتری", f"{info_block(lines)}\n\n{tail}")


async def _render_customer(callback: CallbackQuery, session: AsyncSession, actor: FeatureActor, user_id: int) -> None:
    """Draw the customer's trust; raises ``TrustError`` when the customer is not this shop's."""
    user = await trust.viewable_customer(session, actor.shop_id, user_id)
    standing = await trust.trust_of(session, actor.shop_id, user_id)
    events = (await trust.history(session, actor.shop_id, user_id))[:HISTORY_SHOWN]
    elsewhere = await trust.fakes_elsewhere(session, user_id) if actor.shop_id is None else 0
    rows = [
        [_button(f"{'↩️ ' if event.reversed_at else ''}{_signed(event.delta)} · {event.title}",
                 f"{TRUST_ROOT}:g:{user_id}:{event.id}")]
        for event in events
    ]
    if _can_change(actor):
        rows.append([_button("✏️ تغییر امتیاز", f"{TRUST_ROOT}:a:{user_id}")])
    rows.append([_button("👤 کارت مشتری", _customer_callback(actor, user_id))])
    text = _customer_text(user, standing, elsewhere, has_events=bool(events))
    await _show(callback, session, text, rows, TRUST_LIST_CALLBACK)


@router.callback_query(F.data.regexp(rf"^{TRUST_ROOT}:v:{ID}$"))
async def show_customer(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await _actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    try:
        await _render_customer(callback, session, actor, int(callback.data.split(":")[2]))
    except trust.TrustError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer()


def _event_text(event: CustomerTrustEvent, now: datetime) -> str:
    lines = [
        kv_line("📌", "مورد", html.escape(event.title)),
        kv_line("📊", "اثر", _signed(event.delta)),
        kv_line("⏳", "وضعیت", _state_text(event, now)),
        kv_line("📅", "ثبت", f"{format_date(event.created_at, with_time=True)}، {html.escape(event.actor)}"),
    ]
    if event.payment_id:
        lines.append(kv_line("💳", "پرداخت", f"<code>{event.payment_id}</code>"))
    if note := event.reversal_note or event.note:
        lines.append(kv_line("📝", "توضیح", html.escape(note)))
    return format_message("🛡 سابقهٔ اعتماد", info_block(lines))


@router.callback_query(F.data.regexp(rf"^{TRUST_ROOT}:g:{ID}:{ID}$"))
async def show_event(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await _actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    user_id, event_id = (int(part) for part in callback.data.split(":")[2:])
    try:
        await trust.viewable_customer(session, actor.shop_id, user_id)
        events = await trust.history(session, actor.shop_id, user_id)
        event = next((found for found in events if found.id == event_id), None)
        if event is None:
            raise trust.TrustError(trust.EVENT_GONE)
    except trust.TrustError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer()
    now = datetime.now(timezone.utc)
    rows = []
    if _can_change(actor) and not event.reversed_at:
        if not event.expires_at or event.expires_at > now:
            rows.append([_button("↩️ برگرداندن اثر", f"{TRUST_ROOT}:R:{user_id}:{event.id}")])
        if event.payment_id and event.kind != trust.KIND_FAKE:
            rows.append([_button("⚠️ ثبت رسید جعلی", f"{TRUST_ROOT}:F:{user_id}:{event.payment_id}")])
    await _show(callback, session, _event_text(event, now), rows, f"{TRUST_ROOT}:v:{user_id}")


# ---- changes ----

Work = Callable[[AsyncSession, FeatureActor, int, str], Awaitable[str]]


async def _change(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext | None, actor: FeatureActor, *, label: str, work: Work
) -> None:
    """Ask for the reason, run ``work`` once, commit it with its log entry and draw the customer again."""
    if not _can_change(actor):
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    reason = await take_reason(state, callback)
    if reason is None:
        await ask_reason(callback, state, label=label)
        return
    user_id = int(callback.data.split(":")[2])
    try:
        await trust.viewable_customer(session, actor.shop_id, user_id)
        done = await work(session, actor, user_id, parse_reason(reason))
        await session.commit()
        await _render_customer(callback, session, actor, user_id)
    except (trust.TrustError, ManualAdjustError) as exc:
        await rollback_quiet(session)
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer(f"{done} ✅", show_alert=True)


@router.callback_query(F.data.regexp(rf"^{TRUST_ROOT}:R:{ID}:{ID}$"))
async def undo_event(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext | None = None,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await _actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    event_id = int(callback.data.split(":")[3])

    async def work(session: AsyncSession, actor: FeatureActor, user_id: int, note: str) -> str:
        await trust.reverse_event(session, actor.shop_id, user_id, event_id, note=note, actor=_staff_actor(actor))
        return "اثر این مورد برگردانده شد"

    await _change(callback, session, state, actor, label="علت برگرداندن اثر", work=work)


@router.callback_query(F.data.regexp(rf"^{TRUST_ROOT}:F:{ID}:{ID}$"))
async def record_fake(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext | None = None,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await _actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    payment_id = int(callback.data.split(":")[3])

    async def work(session: AsyncSession, actor: FeatureActor, user_id: int, note: str) -> str:
        if await trust.flag_fake(session, actor.shop_id, payment_id, _staff_actor(actor), note=note) != user_id:
            raise trust.TrustError(trust.PAYMENT_NOT_FOUND)
        is_blocked = await block_after_fakes(session, actor.shop_id, user_id)
        return BLOCKED_TOO if is_blocked else "رسید جعلی ثبت شد"

    await _change(callback, session, state, actor, label="علت ثبت رسید جعلی", work=work)


@router.callback_query(F.data.regexp(rf"^{TRUST_ROOT}:a:{ID}$"))
async def choose_change(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await _actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    if not _can_change(actor):
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    await callback.answer()
    user_id = int(callback.data.split(":")[2])
    rows = [
        [_button(_signed(sign * points), f"{TRUST_ROOT}:A:{user_id}:{sign * points}") for points in ADJUST_CHOICES]
        for sign in (1, -1)
    ]
    text = format_message(
        "✏️ تغییر امتیاز اعتماد", "چند امتیاز اضافه یا کم شود؟ این تغییر تا وقتی برگردانده نشود می‌ماند."
    )
    await _show(callback, session, text, rows, f"{TRUST_ROOT}:v:{user_id}")


def _request_key(callback: CallbackQuery, shop_id: int | None) -> str:
    """One key per «ادامه» message, so a second tap on it applies the change once.

    The shop is part of it: two shops' bots number their messages separately in the same person's chats.
    """
    chat_id = callback.message.chat.id if callback.message else 0
    message_id = callback.message.message_id if callback.message else 0
    return hashlib.sha256(f"{shop_id or 0}:{chat_id}:{message_id}:{callback.data}".encode()).hexdigest()[:32]


@router.callback_query(F.data.regexp(rf"^{TRUST_ROOT}:A:{ID}:-?\d{{1,2}}$"))
async def apply_change(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext | None = None,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await _actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    delta = int(callback.data.split(":")[3])

    async def work(session: AsyncSession, actor: FeatureActor, user_id: int, note: str) -> str:
        await trust.adjust(
            session, actor.shop_id, user_id, delta, note=note,
            request_key=_request_key(callback, actor.shop_id), actor=_staff_actor(actor),
        )
        return "امتیاز اعتماد تغییر کرد"

    await _change(callback, session, state, actor, label="علت تغییر امتیاز", work=work)
