"""«⚙️ قانون پاکسازی» in the owner and shop bots: when services that ended are deleted.

The same rule as the web form (``service_cleanup``), one tap or one number at a time; the whole rule is
checked again on every change. Switching a deletion on asks first and says what it will do. Permission
``service_cleanup``. Callback data: ``scr:h`` the rule, ``scr:c:<rule>`` confirm switching on,
``scr:s:<rule>:<0|1>`` switch.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.feature_actor import FeatureActor, feature_actor
from app.bot.form_wizard import BotContext, Step, Wizard, register_wizard, start_callback, whole_number
from app.bot.nav_input import QuickAnswer
from app.bot.service_cleanup_entries import CLEANUP_RULE_CALLBACK, SERVICE_CLEANUP_CALLBACK
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.formatting import format_message, info_block, kv_line
from app.services.numbers import to_fa_digits
from app.services.service_cleanup import (
    CLEANUP_PERMISSION,
    MAX_DAYS,
    MIN_DAYS,
    CleanupPolicy,
    CleanupPolicyError,
    change_policy,
    cleanup_scope,
    load_policy,
)
from app.services.user_errors import domain_error_text

router = Router(name="service_cleanup_rule_bot")

ROOT = "scr"
SHOP_ACTION = "res_service_cleanup"
TITLE = "⚙️ قانون پاکسازی"
OFF_ANSWER = QuickAnswer("🔕 خاموش (۰)", "0")
# Rule token -> its name, its policy switch, and what is deleted.
RULES: dict[str, tuple[str, str, str]] = {
    "time": ("حذف سرویس منقضی", "time_on", "سرویس‌هایی که منقضی شده‌اند و تا {days} روز تمدید نشوند"),
    "volume": ("حذف سرویس بی‌حجم", "volume_on", "سرویس‌هایی که حجمشان تمام شده و تا {days} روز بستهٔ حجم نگیرند"),
}


async def _authorize(session: AsyncSession, ctx: BotContext) -> FeatureActor | None:
    return await feature_actor(
        session, ctx, permission=CLEANUP_PERMISSION, scope=cleanup_scope, shop_action=SHOP_ACTION
    )


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _days(policy: CleanupPolicy, rule: str) -> str:
    return to_fa_digits(policy.time_days if rule == "time" else policy.volume_days)


def _is_on(policy: CleanupPolicy, rule: str) -> bool:
    return policy.time_on if rule == "time" else policy.volume_on


def _switch(policy: CleanupPolicy, rule: str) -> InlineKeyboardButton:
    label = RULES[rule][0]
    if _is_on(policy, rule):
        return _button(f"✅ {label}: روشن", f"{ROOT}:s:{rule}:0")
    return _button(f"⏸ {label}: خاموش", f"{ROOT}:c:{rule}")


def _warning(days: int) -> str:
    return f"{to_fa_digits(days)} روز مانده به حذف" if days else "خاموش"


def rule_view(policy: CleanupPolicy) -> tuple[str, InlineKeyboardMarkup]:
    lines = [
        kv_line("⛔", "منقضی", f"{'روشن' if policy.time_on else 'خاموش'}، {_days(policy, 'time')} روز بعد"),
        kv_line("🔔", "هشدار اول", _warning(policy.warn_first)),
        kv_line("🔔", "هشدار آخر", _warning(policy.warn_last)),
        kv_line("📉", "بی‌حجم", f"{'روشن' if policy.volume_on else 'خاموش'}، {_days(policy, 'volume')} روز بعد"),
    ]
    rows = [
        [_switch(policy, "time")],
        [_button("📅 مهلت بعد از انقضا", start_callback(TIME_DAYS))],
        [_button("🔔 هشدار اول", start_callback(WARN_FIRST)), _button("🔔 هشدار آخر", start_callback(WARN_LAST))],
        [_switch(policy, "volume")],
        [_button("📅 مهلت بعد از اتمام حجم", start_callback(VOLUME_DAYS))],
        [kb.back_button(None, SERVICE_CLEANUP_CALLBACK)],
    ]
    return format_message(TITLE, info_block(lines)), InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_view(policy: CleanupPolicy, rule: str) -> tuple[str, InlineKeyboardMarkup]:
    label, _switch_field, target = RULES[rule]
    body = (
        f"⚠️ از این پس {target.format(days=_days(policy, rule))}، همراه کاربر پنلشان خودکار و برای همیشه حذف می‌شوند. "
        "برای سرویس‌هایی که از قبل تمام شده‌اند، مهلت از همین حالا شمرده می‌شود."
    )
    rows = [[_button("✅ بله، روشن شود", f"{ROOT}:s:{rule}:1")], [kb.back_button(None, CLEANUP_RULE_CALLBACK)]]
    return format_message(f"روشن‌کردن {label}", body), InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data.regexp(rf"^{ROOT}:(h|c:(time|volume)|s:(time|volume):[01])$"))
async def cleanup_rule_callback(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await _authorize(session, BotContext(db_user, is_reseller_bot, reseller_owner_id))
    if actor is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    _root, view, *args = callback.data.split(":")
    if view == "s":
        # The button carries the wanted state, so a second tap changes nothing.
        try:
            policy = await change_policy(session, shop_id=actor.shop_id, **{RULES[args[0]][1]: args[1]})
        except CleanupPolicyError as exc:
            await callback.answer(domain_error_text(exc), show_alert=True)
            return
    else:
        policy = await load_policy(session, shop_id=actor.shop_id)
    text, markup = confirm_view(policy, args[0]) if view == "c" else rule_view(policy)
    await callback.answer("ذخیره شد ✅" if view == "s" else None)
    if callback.message:
        await safe_edit_text(callback.message, text, reply_markup=markup)


def _saver(field: str) -> Callable[[AsyncSession, FeatureActor, dict[str, Any]], Awaitable[str]]:
    async def save(session: AsyncSession, actor: FeatureActor, values: dict[str, Any]) -> str:
        await change_policy(session, shop_id=actor.shop_id, **{field: values[field]})
        return "قانون پاکسازی ذخیره شد."

    return save


def _days_form(
    key: str, field: str, label: str, prompt: str, *, low: int = MIN_DAYS, quick: tuple[QuickAnswer, ...]
) -> Wizard:
    return register_wizard(Wizard(
        key=key,
        title=label,
        steps=(Step(field, label, prompt, parse=whole_number(label, low, MAX_DAYS), quick=quick),),
        authorize=_authorize,
        submit=_saver(field),
        back=lambda _actor: CLEANUP_RULE_CALLBACK,
    ))


def _day_answers(*days: int) -> tuple[QuickAnswer, ...]:
    return tuple(QuickAnswer(f"{to_fa_digits(day)} روز", str(day)) for day in days)


TIME_DAYS = _days_form(
    "scr_time", "time_days", "مهلت بعد از انقضا",
    "سرویس منقضی بعد از چند روز حذف شود؟ (۱ تا ۳۶۵)", quick=_day_answers(5, 7, 14, 30),
)
VOLUME_DAYS = _days_form(
    "scr_vol", "volume_days", "مهلت بعد از اتمام حجم",
    "سرویسی که حجمش تمام شده بعد از چند روز حذف شود؟ (۱ تا ۳۶۵)", quick=_day_answers(7, 14, 30, 60),
)
WARN_FIRST = _days_form(
    "scr_w1", "warn_first", "هشدار اول", "هشدار اول چند روز مانده به حذف فرستاده شود؟ باید کمتر از مهلت انقضا باشد.",
    low=0, quick=(*_day_answers(3, 5, 7), OFF_ANSWER),
)
WARN_LAST = _days_form(
    "scr_w2", "warn_last", "هشدار آخر", "هشدار آخر چند روز مانده به حذف فرستاده شود؟ باید کمتر از هشدار اول باشد.",
    low=0, quick=(*_day_answers(1, 2), OFF_ANSWER),
)
