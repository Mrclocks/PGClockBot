"""«🧾 حذف سفارش‌های رهاشده» in the owner and shop bots: the deletion rules and a run by hand.

The same rules as the web cleanup tab (``order_purge``): which order and payment states are
deleted, after how many days, and whether the nightly job runs them. A run deletes at most one
batch, only rows of the signed-in shop, and never an order whose money may still move, so
running it twice deletes nothing the first run left on purpose. Permission ``orders_purge``.
Callback data: ``opg:<view>[:<arg>[:<target>]]``.
"""

from __future__ import annotations

import html
from dataclasses import replace
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.feature_actor import FeatureActor, feature_actor
from app.bot.form_wizard import BotContext, Step, Wizard, register_wizard, start_callback, whole_number
from app.bot.settings_groups import back_from_door
from app.bot.tg_utils import safe_edit_text
from app.bot.upkeep_entries import ORDER_PURGE_CALLBACK
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.db_safe import rollback_quiet
from app.services.numbers import to_fa_digits
from app.services.order_purge import (
    MAX_DAYS,
    MIN_DAYS,
    ORDER_TAGS,
    PAYMENT_TAGS,
    PURGE_PERMISSION,
    PurgeRules,
    count_purgeable,
    purge_scope,
    record_purge_run,
    rules_from_settings,
    run_purge,
    save_rules,
)
from app.services.user_errors import domain_error_text
from app.services.users import get_all_settings

router = Router(name="order_purge_bot")

ROOT = "opg"
TITLE = "🧾 حذف سفارش‌های رهاشده"
INTRO = (
    "سفارش‌ها و پرداخت‌های وضعیت‌های روشن، اگر از تعداد روز تعیین‌شده قدیمی‌تر باشند، کامل حذف می‌شوند. "
    "سفارشی که پولش هنوز ممکن است جابه‌جا شود حذف نمی‌شود."
)
ALL_TAGS = (*ORDER_TAGS, *PAYMENT_TAGS)
SHOP_ACTION = "res_order_purge"
RUN_CONFIRM = "⚠️ {count} ردیف (سفارش و پرداخت) برای همیشه حذف می‌شود. این کار برگشت ندارد."


async def _authorize(session: AsyncSession, ctx: BotContext) -> FeatureActor | None:
    return await feature_actor(session, ctx, permission=PURGE_PERMISSION, scope=purge_scope, shop_action=SHOP_ACTION)


def _back(actor: FeatureActor) -> str:
    return back_from_door(ORDER_PURGE_CALLBACK) if actor.shop_id is None else actor.hub_back


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


async def _rules(session: AsyncSession, actor: FeatureActor) -> PurgeRules:
    return rules_from_settings(await get_all_settings(session, reseller_id=actor.shop_id))


def home_view(rules: PurgeRules, waiting: int, back: str) -> tuple[str, InlineKeyboardMarkup]:
    lines = [
        f"<b>{TITLE}</b>",
        html.escape(INTRO),
        "",
        f"بعد از: {to_fa_digits(rules.days)} روز",
        f"اجرای خودکار شبانه: {'روشن ✅' if rules.auto else 'خاموش ⏸'}",
        f"آمادهٔ حذف همین حالا: {to_fa_digits(waiting)} ردیف",
    ]
    rows = []
    for index, tag in enumerate(ALL_TAGS):
        on = tag.token in rules.tags
        table = "سفارش" if tag in ORDER_TAGS else "پرداخت"
        rows.append([_button(f"{'✅' if on else '⬜️'} {table} {tag.label}", f"{ROOT}:t:{index}:{0 if on else 1}")])
    rows.append([_button("⏸ اجرای خودکار خاموش" if rules.auto else "▶️ اجرای خودکار روشن", f"{ROOT}:a:{0 if rules.auto else 1}")])
    rows.append([_button("📅 تعداد روز", start_callback(DAYS_WIZARD))])
    if rules.tags and waiting:
        rows.append([_button("🗑 همین حالا اجرا شود", f"{ROOT}:r")])
    rows.append([kb.back_button(None, back)])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_view(waiting: int) -> tuple[str, InlineKeyboardMarkup]:
    rows = [[_button("🗑 بله، حذف شود", f"{ROOT}:R")], [kb.back_button(None, ORDER_PURGE_CALLBACK)]]
    return RUN_CONFIRM.format(count=to_fa_digits(waiting)), InlineKeyboardMarkup(inline_keyboard=rows)


def _target(parts: list[str], index: int) -> bool:
    if len(parts) <= index or parts[index] not in {"0", "1"}:
        raise ValueError(feedback.INVALID)
    return parts[index] == "1"


def _tag_change(rules: PurgeRules, parts: list[str]) -> PurgeRules:
    raw = parts[2] if len(parts) > 2 else ""
    if not raw.isdigit() or int(raw) >= len(ALL_TAGS):
        raise ValueError(feedback.INVALID)
    token = ALL_TAGS[int(raw)].token
    tags = rules.tags | {token} if _target(parts, 3) else rules.tags - {token}
    return replace(rules, tags=frozenset(tags))


async def _waiting(session: AsyncSession, actor: FeatureActor, rules: PurgeRules) -> int:
    if not rules.tags:
        return 0
    return (await count_purgeable(session, shop_id=actor.shop_id, tags=rules.tags, days=rules.days)).total


async def _run(session: AsyncSession, actor: FeatureActor, rules: PurgeRules) -> str:
    if not rules.tags:
        raise ValueError("هیچ وضعیتی برای حذف روشن نیست")
    done = await run_purge(session, shop_id=actor.shop_id, tags=rules.tags, days=rules.days)
    await record_purge_run(session, shop_id=actor.shop_id, kind="manual", counts=done)
    left = await _waiting(session, actor, rules)
    message = f"{to_fa_digits(done.orders)} سفارش و {to_fa_digits(done.payments)} پرداخت حذف شد"
    return f"{message}؛ {to_fa_digits(left)} ردیف دیگر مانده، دوباره اجرا کنید" if left else message


async def _screen(session: AsyncSession, actor: FeatureActor, parts: list[str]) -> tuple[tuple[str, InlineKeyboardMarkup], str]:
    """The screen to show and an optional alert."""
    view = parts[1] if len(parts) > 1 else ""
    rules = await _rules(session, actor)
    alert = ""
    if view == "t":
        rules = _tag_change(rules, parts)
        await save_rules(session, shop_id=actor.shop_id, rules=rules)
    elif view == "a":
        rules = replace(rules, auto=_target(parts, 2))
        await save_rules(session, shop_id=actor.shop_id, rules=rules)
    elif view == "R":
        alert = await _run(session, actor, rules)
    elif view not in {"h", "r"}:
        raise ValueError(feedback.INVALID)
    waiting = await _waiting(session, actor, rules)
    if view == "r" and rules.tags and waiting:
        return confirm_view(waiting), alert
    return home_view(rules, waiting, _back(actor)), alert


@router.callback_query(F.data.startswith(f"{ROOT}:"))
async def order_purge_callback(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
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


async def _save_days(session: AsyncSession, actor: FeatureActor, values: dict[str, Any]) -> str:
    rules = await _rules(session, actor)
    await save_rules(session, shop_id=actor.shop_id, rules=replace(rules, days=int(values["days"])))
    return "تعداد روز ذخیره شد."


DAYS_WIZARD = register_wizard(Wizard(
    key="opg_days",
    title="تعداد روز",
    steps=(Step("days", "تعداد روز", f"سفارش‌ها بعد از چند روز حذف شوند؟ ({to_fa_digits(MIN_DAYS)} تا {to_fa_digits(MAX_DAYS)})",
                parse=whole_number("تعداد روز", MIN_DAYS, MAX_DAYS)),),
    authorize=_authorize,
    submit=_save_days,
    back=lambda _actor: ORDER_PURGE_CALLBACK,
))
