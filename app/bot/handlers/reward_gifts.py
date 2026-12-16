"""«🎁 هدیه‌های من»: the customer's gifts, and putting a volume or days gift on a service.

A service gift is received from ``service_gifts``.

The screens only parse the callback, ask ``reward_grants`` / ``reward_grant_apply`` and render.
Every id in the callback data is checked against the customer and the shop of this bot there.
"""

from __future__ import annotations

import html
from datetime import datetime

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, RewardGrant, UserService
from app.services import bot_feedback_texts as feedback
from app.services.date_display import format_date
from app.services.formatting import format_message
from app.services.numbers import to_fa_digits
from app.services.redact import user_safe_error
from app.services.reward_grant_apply import GiftInReview, apply_grant, usable_services
from app.services.reward_grants import (
    SOURCE_LABELS,
    GrantStatus,
    customer_grant,
    grant_amount_label,
    is_service_grant,
    list_customer_grants,
)
from app.services.service_preferences import service_label
from app.services.users import current_shop_reseller_id, get_all_settings

router = Router(name="reward_gifts")

LIST_CALLBACK = "rg:list"
INVITE_CALLBACK = "ref:home"
TITLE = "🎁 هدیه‌های من"
EMPTY_TEXT = "هنوز هدیه‌ای ندارید.\nبا دعوت دوستان، کش‌بک یا جوایز باشگاه، هدیهٔ حجم، روز یا سرویس می‌گیرید."
STATUS_ICONS: dict[str, str] = {
    GrantStatus.AVAILABLE: "✅",
    GrantStatus.PENDING: "⏳",
    GrantStatus.APPLYING: "🔄",
    GrantStatus.REVIEW: "🔎",
}


def _date(moment: datetime) -> str:
    return html.escape(to_fa_digits(format_date(moment)))


def _grant_line(grant: RewardGrant) -> str:
    head = f"{STATUS_ICONS.get(grant.status, '•')} <b>{html.escape(grant_amount_label(grant))}</b>"
    head += f" · {html.escape(SOURCE_LABELS.get(grant.source, 'هدیه'))}"
    if grant.status == GrantStatus.AVAILABLE:
        detail = f"مهلت استفاده تا {_date(grant.expires_at)}"
    elif grant.status == GrantStatus.PENDING:
        detail = f"قابل استفاده از {_date(grant.available_at)}"
    elif grant.status == GrantStatus.APPLYING:
        detail = "در حال ساخت سرویس" if is_service_grant(grant) else "در حال اعمال روی سرویس"
    else:
        detail = "در حال بررسی پشتیبانی"
    return f"{head}\n    {detail}"


def _use_button(grant: RewardGrant) -> InlineKeyboardButton:
    label = grant_amount_label(grant)
    if is_service_grant(grant):
        return InlineKeyboardButton(text=f"🎁 دریافت {label}"[:64], callback_data=f"rg:s:{int(grant.id)}")
    return InlineKeyboardButton(text=f"🎁 استفاده از {label}"[:64], callback_data=f"rg:u:{int(grant.id)}")


def _list_view(grants: list[RewardGrant], ui: dict) -> tuple[str, InlineKeyboardMarkup]:
    body = "\n".join(_grant_line(g) for g in grants) if grants else EMPTY_TEXT
    rows = [[_use_button(g)] for g in grants if g.status == GrantStatus.AVAILABLE]
    rows.append([kb.back_button(ui, INVITE_CALLBACK)])
    return format_message(TITLE, body), InlineKeyboardMarkup(inline_keyboard=rows)


def grant_ids(data: str | None, count: int) -> tuple[int, ...] | None:
    """The ``count`` positive ids after ``rg:<step>:``; None for anything else."""
    parts = (data or "").split(":")[2:]
    if len(parts) != count or not all(p.isdigit() and len(p) <= 10 for p in parts):
        return None
    values = tuple(int(p) for p in parts)
    return values if all(v > 0 for v in values) else None


async def render_gift_list(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    grants = await list_customer_grants(session, user_id=int(db_user.id), shop_id=current_shop_reseller_id())
    text, markup = _list_view(grants, await get_all_settings(session))
    if callback.message:
        await safe_edit_text(callback.message, text, reply_markup=markup)


@router.callback_query(F.data == LIST_CALLBACK)
async def gifts_list(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    await callback.answer()
    await render_gift_list(callback, session, db_user)


@router.callback_query(F.data.startswith("rg:u:"))
async def gift_pick_service(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    ids = grant_ids(callback.data, 1)
    if ids is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    try:
        grant = await customer_grant(session, user_id=int(db_user.id), shop_id=current_shop_reseller_id(),
                                     grant_id=ids[0])
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    if grant.status != GrantStatus.AVAILABLE:
        await callback.answer("این هدیه الان قابل استفاده نیست", show_alert=True)
        await render_gift_list(callback, session, db_user)
        return
    await callback.answer()
    services = await usable_services(session, grant)
    ui = await get_all_settings(session)
    rows = [
        [InlineKeyboardButton(text=f"📦 {service_label(s)}"[:64], callback_data=f"rg:c:{int(grant.id)}:{int(s.id)}")]
        for s in services
    ]
    rows.append([kb.back_button(ui, LIST_CALLBACK)])
    amount = html.escape(grant_amount_label(grant))
    body = (f"{amount} به کدام سرویس اضافه شود؟" if services else
            "سرویسی ندارید که این هدیه را بپذیرد (سرویس فعال با حجم و زمان محدود).\n"
            f"تا {_date(grant.expires_at)} فرصت دارید؛ بعد از خرید سرویس دوباره سر بزنید.")
    if callback.message:
        await safe_edit_text(callback.message, format_message(TITLE, body),
                             reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("rg:c:"))
async def gift_confirm(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    ids = grant_ids(callback.data, 2)
    if ids is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    grant_id, service_id = ids
    try:
        grant = await customer_grant(session, user_id=int(db_user.id), shop_id=current_shop_reseller_id(),
                                     grant_id=grant_id)
    except ValueError as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    from app.services.service_scope import customer_may_use_service

    service = await session.get(UserService, service_id)
    if service is None or not await customer_may_use_service(
        session, service, int(db_user.id), current_shop_reseller_id()
    ):
        await callback.answer("سرویس پیدا نشد", show_alert=True)
        return
    await callback.answer()
    ui = await get_all_settings(session)
    body = (
        f"<b>{html.escape(grant_amount_label(grant))}</b> به سرویس "
        f"<code>{html.escape(service_label(service))}</code> اضافه شود؟\n"
        "بعد از تأیید، هدیه روی همین سرویس می‌ماند و جابه‌جا نمی‌شود."
    )
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ تأیید و اعمال", callback_data=f"rg:y:{grant_id}:{service_id}")],
        [kb.back_button(ui, f"rg:u:{grant_id}")],
    ])
    if callback.message:
        await safe_edit_text(callback.message, format_message(TITLE, body), reply_markup=markup)


@router.callback_query(F.data.startswith("rg:y:"))
async def gift_apply(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    ids = grant_ids(callback.data, 2)
    if ids is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    grant_id, service_id = ids
    try:
        grant = await apply_grant(session, user_id=int(db_user.id), shop_id=current_shop_reseller_id(),
                                  grant_id=grant_id, service_id=service_id)
    except GiftInReview as exc:
        await callback.answer()
        await _show_result(callback, session, f"🔎 {html.escape(str(exc))}")
        return
    except ValueError as exc:
        await callback.answer(user_safe_error(exc, limit=190), show_alert=True)
        await render_gift_list(callback, session, db_user)
        return
    await callback.answer("انجام شد")
    service = await session.get(UserService, service_id)
    name = html.escape(service_label(service)) if service else ""
    await _show_result(callback, session,
                       f"✅ <b>{html.escape(grant_amount_label(grant))}</b> به سرویس <code>{name}</code> اضافه شد.")


async def _show_result(callback: CallbackQuery, session: AsyncSession, body: str) -> None:
    ui = await get_all_settings(session)
    markup = InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(ui, LIST_CALLBACK)]])
    if callback.message:
        await safe_edit_text(callback.message, format_message(TITLE, body), reply_markup=markup)
