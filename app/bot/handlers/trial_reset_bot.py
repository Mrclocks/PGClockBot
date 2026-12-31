"""«🔁 ریست کاربران تست» in the owner and shop bots: let a group of trial takers take a trial again.

The same tool as the web page (``trial_reset``): one row per group with how many a reset reaches
now, and a reset behind a confirmation that carries that count, so a reset never reaches more
customers than were shown and a repeated tap finds no one left. Needs ``trial_users`` and
``trial_reset``. Callback data: ``trr:<h|a|A>[:<group>:<count>]``.
"""

from __future__ import annotations

import html
from dataclasses import replace

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.feature_actor import FeatureActor, feature_actor
from app.bot.form_wizard import BotContext
from app.bot.tg_utils import safe_edit_text
from app.bot.upkeep_entries import TRIAL_RESET_CALLBACK
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.db_safe import rollback_quiet
from app.services.finance_tabs import trial_users_shop_scope
from app.services.numbers import to_fa_digits
from app.services.trial_reset import (
    RetrialGroupCount,
    parse_confirmed,
    parse_group,
    reset_trial_group,
    retrial_group_counts,
)
from app.services.user_errors import domain_error_text

router = Router(name="trial_reset_bot")

ROOT = "trr"
RESET_PERMISSION = "trial_reset"
TRIAL_LIST_CALLBACK = "tru:l:all:0"
TITLE = "🔁 ریست کاربران تست"
INTRO = "کاربران گروه انتخاب‌شده دوباره می‌توانند از این فروشگاه تست بگیرند. کاربران مسدود یا با تست فعال ریست نمی‌شوند."
CONFIRM = (
    "⚠️ {count} کاربر گروه «{label}» دوباره می‌توانند تست بگیرند. "
    "سفارش‌ها و سرویس‌های قبلی‌شان دست نمی‌خورد."
)
BUYERS_CLOSED = "تست برای خریداران بسته است؛ اول «نمایش به مشتریان» را در پلن تست روشن کنید"
NONE_LEFT = "کسی از این گروه برای ریست نمانده بود"


def reset_scope(staff: dict) -> int | None:
    """Both permissions, as the web page asks: seeing trial takers and resetting them."""
    trial_users_shop_scope(staff)
    return trial_users_shop_scope(staff, RESET_PERMISSION)


async def _authorize(session: AsyncSession, ctx: BotContext) -> FeatureActor | None:
    return await feature_actor(session, ctx, permission=RESET_PERMISSION, scope=reset_scope, shop_action="res_users")


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


def home_view(groups: tuple[RetrialGroupCount, ...]) -> tuple[str, InlineKeyboardMarkup]:
    lines = [f"<b>{TITLE}</b>", html.escape(INTRO), ""]
    rows = []
    for group in groups:
        if group.is_closed:
            lines.append(f"• {html.escape(group.label)}: {BUYERS_CLOSED}")
            continue
        lines.append(f"• {html.escape(group.label)}: {to_fa_digits(group.ready)} آمادهٔ ریست از {to_fa_digits(group.trials)} تست‌گرفته")
        if group.ready:
            rows.append([_button(f"🔁 {group.label} ({to_fa_digits(group.ready)})", f"{ROOT}:a:{group.key}:{group.ready}")])
    rows.append([kb.back_button(None, TRIAL_LIST_CALLBACK)])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_view(group: RetrialGroupCount) -> tuple[str, InlineKeyboardMarkup]:
    rows = [
        [_button("🔁 بله، ریست شود", f"{ROOT}:A:{group.key}:{group.ready}")],
        [kb.back_button(None, TRIAL_RESET_CALLBACK)],
    ]
    text = CONFIRM.format(count=to_fa_digits(group.ready), label=html.escape(group.label))
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


async def _screen(session: AsyncSession, actor: FeatureActor, parts: list[str]) -> tuple[tuple[str, InlineKeyboardMarkup], str]:
    view = parts[1] if len(parts) > 1 else ""
    alert = ""
    confirmed = 0
    if view in {"a", "A"}:
        group = parse_group(parts[2] if len(parts) > 2 else "")
        confirmed = parse_confirmed(parts[3] if len(parts) > 3 else "")
        if view == "A":
            reset = await reset_trial_group(session, staff=actor.staff, shop_id=actor.shop_id, group=group, confirmed=confirmed)
            alert = f"{to_fa_digits(reset)} کاربر می‌توانند دوباره تست بگیرند" if reset else NONE_LEFT
    elif view != "h":
        raise ValueError(feedback.INVALID)
    groups = await retrial_group_counts(session, shop_id=actor.shop_id)
    chosen = next((g for g in groups if view == "a" and g.key == parts[2]), None)
    if chosen is not None and chosen.ready:
        # The confirmation shows the count as it is now, never more than the button promised.
        return confirm_view(replace(chosen, ready=min(chosen.ready, confirmed))), alert
    return home_view(groups), alert


@router.callback_query(F.data.startswith(f"{ROOT}:"))
async def trial_reset_callback(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    ctx = BotContext(db_user=db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    actor = await _authorize(session, ctx)
    if actor is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    try:
        (text, markup), alert = await _screen(session, actor, (callback.data or "").split(":"))
    except ValueError as exc:
        await rollback_quiet(session)
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    await callback.answer(alert, show_alert=bool(alert))
    if callback.message:
        await safe_edit_text(callback.message, text, reply_markup=markup)


async def can_reset(session: AsyncSession, ctx: BotContext) -> bool:
    """Whether the trial list should offer «ریست کاربران تست» to this person."""
    return await _authorize(session, ctx) is not None
