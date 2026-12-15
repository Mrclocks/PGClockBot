"""«⚙️ تخفیف خودکار» in the owner and shop bots: the shop's automatic discount rules.

List, switch on or off, delete with a confirmation, and a short form for a new rule, through the
same ``discount_rule_admin`` service the web page uses (it validates every field and scopes every
read and write by the shop). The rule's plan limits, use caps, priority, the budget and the
coupon program stay on the web page. Callback data: ``drl:<view>[:<rule id>]``.
"""

from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.feature_actor import FeatureActor, feature_actor
from app.bot.form_wizard import BotContext, Choice, Step, Wizard, register_wizard, whole_number
from app.bot.nav_inline import present_nav_panel
from app.bot.shop_marketing_entries import DISCOUNT_RULES_CALLBACK, SHOP_DISCOUNT_RULES_ACTION
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, DiscountRule
from app.services import bot_feedback_texts as feedback
from app.services.db_safe import rollback_quiet
from app.services.discount_rule_admin import (
    DAY_AUDIENCES,
    DISCOUNT_RULES_PERMISSION,
    MAX_COUNT,
    MAX_DAYS,
    MAX_MONEY,
    RuleInput,
    delete_rule,
    discount_rule_scope,
    list_rules,
    rule_view,
    save_rule,
    set_rule_enabled,
)
from app.services.discount_rules import AUDIENCE_REPEAT, BPS, EVENT_ADDON, EVENT_NEW, EVENT_RENEW, MAX_REDUCTION_BPS
from app.services.formatting import format_toman
from app.services.numbers import to_fa_digits
from app.services.user_errors import domain_error_text

router = Router(name="discount_rule_bot")

ROOT = "drl"
TITLE = "⚙️ تخفیف خودکار"
INTRO = "قانون‌ها بدون کد روی خرید مشتریانِ گروه انتخاب‌شده اعمال می‌شوند. سقف استفاده، محدودیت پلن، بودجه و کوپن برگشت در وب‌پنل است."
AUDIENCE_CHOICES = (
    Choice("all", "همهٔ مشتریان"),
    Choice("first", "اولین خرید"),
    Choice("repeat", "مشتریان قبلی"),
    Choice("returning", "مشتریان برگشتی"),
    Choice("early_renewal", "تمدید زودهنگام"),
)
EVENT_CHOICES = (
    Choice(EVENT_NEW, "خرید تازه"),
    Choice(EVENT_RENEW, "تمدید"),
    Choice(f"{EVENT_NEW},{EVENT_RENEW}", "خرید تازه و تمدید"),
    Choice(f"{EVENT_NEW},{EVENT_RENEW},{EVENT_ADDON}", "همه (با حجم و زمان اضافه)"),
)
MODE_CHOICES = (Choice("percent", "٪ درصدی"), Choice("fixed", "💰 مبلغ ثابت"))
DELETE_CONFIRM = "⚠️ قانون «{name}» حذف شود؟ سفارش‌هایی که تخفیف گرفته‌اند همان می‌مانند؛ فقط خریدهای بعدی عوض می‌شوند."
_AUDIENCE_LABELS = {choice.value: choice.label for choice in AUDIENCE_CHOICES}
_EVENT_LABELS = {EVENT_NEW: "تازه", EVENT_RENEW: "تمدید", EVENT_ADDON: "اضافه"}


async def _authorize(session: AsyncSession, ctx: BotContext) -> FeatureActor | None:
    return await feature_actor(
        session, ctx, permission=DISCOUNT_RULES_PERMISSION, scope=discount_rule_scope,
        shop_action=SHOP_DISCOUNT_RULES_ACTION,
    )


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


def _reduction(rule: DiscountRule, now: datetime) -> str:
    if rule.mode == "fixed":
        return format_toman(int(rule.fixed_amount or 0))
    return f"{to_fa_digits(rule_view(rule, now=now).percent)}٪"


def list_view(rules: list[DiscountRule], back: str, *, now: datetime) -> tuple[str, InlineKeyboardMarkup]:
    rows = [
        [_button(f"{'🟢' if rule.enabled else '⚪️'} {rule.name} · {_reduction(rule, now)}", f"{ROOT}:i:{rule.id}")]
        for rule in rules
    ]
    rows.append([_button("➕ قانون تازه", f"wz:{CREATE_WIZARD.key}:go")])
    rows.append([kb.back_button(None, back)])
    body = html.escape(INTRO) if rules else f"{html.escape(INTRO)}\n\nهنوز قانونی نساخته‌اید."
    return f"<b>{TITLE}</b>\n{body}", InlineKeyboardMarkup(inline_keyboard=rows)


def item_view(rule: DiscountRule, *, now: datetime) -> tuple[str, InlineKeyboardMarkup]:
    view = rule_view(rule, now=now)
    events = "، ".join(_EVENT_LABELS.get(e, e) for e in (rule.events or "").split(",") if e)
    lines = [
        f"<b>⚙️ {html.escape(rule.name)}</b>",
        f"وضعیت: {'فعال 🟢' if rule.enabled else 'خاموش ⚪️'}{' (پایان‌یافته)' if view.is_expired else ''}",
        f"مشتریان: {_AUDIENCE_LABELS.get(rule.audience, rule.audience)}",
        f"نوع خرید: {events}",
        f"تخفیف: {_reduction(rule, now)}",
        f"حداقل خرید: {format_toman(int(rule.min_order_amount or 0)) if rule.min_order_amount else 'ندارد'}",
        f"استفاده‌شده: {to_fa_digits(int(rule.used_count or 0))}",
    ]
    if view.remaining_days is not None and not view.is_expired:
        lines.append(f"روزهای باقی‌مانده: {to_fa_digits(view.remaining_days)}")
    rows = [
        # The button carries the state it sets, so a repeated tap changes nothing the second time.
        [_button("⏸ خاموش کن" if rule.enabled else "▶️ روشن کن", f"{ROOT}:e:{rule.id}:{0 if rule.enabled else 1}")],
        [_button("🗑 حذف", f"{ROOT}:x:{rule.id}")],
        [kb.back_button(None, DISCOUNT_RULES_CALLBACK)],
    ]
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_view(rule: DiscountRule) -> tuple[str, InlineKeyboardMarkup]:
    rows = [[_button("🗑 بله، حذف شود", f"{ROOT}:X:{rule.id}")], [kb.back_button(None, f"{ROOT}:i:{rule.id}")]]
    return DELETE_CONFIRM.format(name=html.escape(rule.name)), InlineKeyboardMarkup(inline_keyboard=rows)


async def _apply(session: AsyncSession, actor: FeatureActor, view: str, rule_id: int, target: str) -> None:
    if view == "e" and target in {"0", "1"}:
        await set_rule_enabled(session, actor.shop_id, rule_id, target == "1")
    elif view == "X":
        await delete_rule(session, actor.shop_id, rule_id)


async def _screen(session: AsyncSession, actor: FeatureActor, parts: list[str]) -> tuple[str, InlineKeyboardMarkup]:
    view = parts[1]
    rule_id = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
    now = datetime.now(timezone.utc)
    if view in {"e", "X"}:
        await _apply(session, actor, view, rule_id, parts[3] if len(parts) > 3 else "")
    rules = await list_rules(session, actor.shop_id)
    found = next((r for r in rules if r.id == rule_id), None)
    if view in {"i", "e"} and found is not None:
        return item_view(found, now=now)
    if view == "x" and found is not None:
        return confirm_view(found)
    return list_view(rules, actor.hub_back, now=now)


@router.callback_query(F.data.startswith(f"{ROOT}:"))
async def discount_rule_callback(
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
        text, markup = await _screen(session, actor, (callback.data or "").split(":"))
    except ValueError as exc:
        await rollback_quiet(session)
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    await callback.answer()
    if callback.message:
        await safe_edit_text(callback.message, text, reply_markup=markup)


async def open_discount_rule_panel(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
    **_kw: Any,
) -> None:
    """Hub leaf for reply navigation (the inline hubs open ``drl:h`` directly)."""
    ctx = BotContext(db_user=db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    actor = await _authorize(session, ctx)
    if actor is None:
        await message.answer(feedback.NO_ACCESS)
        return
    rules = await list_rules(session, actor.shop_id)
    text, markup = list_view(rules, actor.hub_back, now=datetime.now(timezone.utc))
    await present_nav_panel(message, text=text, inline=markup, state=state)


# ---- new rule form -------------------------------------------------------------------------------


def _name(raw: str) -> str:
    text = raw.strip()
    if not 1 <= len(text) <= 128:
        raise ValueError("نام قانون باید بین ۱ تا ۱۲۸ نویسه باشد")
    return text


def rule_input(values: dict[str, Any], *, now: datetime) -> RuleInput:
    """The rule the form describes; fields the form does not ask keep the web form's defaults."""
    mode = "fixed" if values.get("mode") == "fixed" else "percent"
    days = int(values.get("ends_days") or 0)
    return RuleInput(
        name=str(values.get("name") or ""),
        audience=str(values.get("audience") or ""),
        min_purchases=int(values.get("min_purchases") or 0),
        audience_days=int(values.get("audience_days") or 0),
        events=str(values.get("events") or ""),
        plan_ids=None,
        mode=mode,
        percent_bps=int(values.get("percent") or 0) * (BPS // 100) if mode == "percent" else 0,
        fixed_amount=int(values.get("fixed") or 0) if mode == "fixed" else 0,
        max_per_order=int(values["max_per_order"]) if int(values.get("max_per_order") or 0) > 0 else None,
        min_order_amount=int(values.get("min_order") or 0),
        customer_max_count=None,
        max_uses=None,
        ends_at=now + timedelta(days=days) if days > 0 else None,
        priority=0,
    )


async def _create(session: AsyncSession, actor: FeatureActor, values: dict[str, Any]) -> str:
    try:
        rule = await save_rule(session, actor.shop_id, rule_input(values, now=datetime.now(timezone.utc)))
    except ValueError:
        await rollback_quiet(session)
        raise
    return f"قانون «{html.escape(rule.name)}» فعال شد."


_MAX_PERCENT = MAX_REDUCTION_BPS // (BPS // 100)
CREATE_WIZARD = register_wizard(Wizard(
    key="drl_new",
    title="قانون تخفیف خودکار تازه",
    steps=(
        Step("name", "نام", "نام قانون را بفرستید.", parse=_name),
        Step("audience", "مشتریان", "این تخفیف برای کدام مشتریان است؟", choices=AUDIENCE_CHOICES),
        Step("min_purchases", "حداقل خرید قبلی", "حداقل چند خرید قبلی لازم است؟",
             parse=whole_number("حداقل خرید قبلی", 1, MAX_COUNT), when=lambda v: v.get("audience") == AUDIENCE_REPEAT),
        Step("audience_days", "تعداد روز", "تعداد روز را بفرستید (برگشتی: روزهای بدون خرید؛ تمدید زودهنگام: روزهای مانده).",
             parse=whole_number("تعداد روز", 1, MAX_DAYS), when=lambda v: v.get("audience") in DAY_AUDIENCES),
        Step("events", "نوع خرید", "روی کدام خریدها اعمال شود؟", choices=EVENT_CHOICES),
        Step("mode", "نوع تخفیف", "نوع تخفیف:", choices=MODE_CHOICES),
        Step("percent", "درصد", f"چند درصد؟ (۱ تا {to_fa_digits(_MAX_PERCENT)})",
             parse=whole_number("درصد", 1, _MAX_PERCENT), when=lambda v: v.get("mode") != "fixed"),
        Step("fixed", "مبلغ", "مبلغ تخفیف را به تومان بفرستید.",
             parse=whole_number("مبلغ ثابت", 1, MAX_MONEY), when=lambda v: v.get("mode") == "fixed"),
        Step("max_per_order", "سقف هر سفارش", "سقف تخفیف هر سفارش به تومان (۰ = بدون سقف).",
             parse=whole_number("سقف هر سفارش", 0, MAX_MONEY), when=lambda v: v.get("mode") != "fixed"),
        Step("min_order", "حداقل خرید", "حداقل مبلغ خرید به تومان (۰ = بدون حداقل).",
             parse=whole_number("حداقل خرید", 0, MAX_MONEY)),
        Step("ends_days", "مدت", "چند روز فعال بماند؟ (۰ = بدون پایان)", parse=whole_number("مدت", 0, MAX_DAYS)),
    ),
    authorize=_authorize,
    submit=_create,
    back=lambda _actor: DISCOUNT_RULES_CALLBACK,
    labels={
        "audience": lambda value: _AUDIENCE_LABELS.get(value, str(value)),
        "events": lambda value: dict((c.value, c.label) for c in EVENT_CHOICES).get(value, str(value)),
        "mode": lambda value: dict((c.value, c.label) for c in MODE_CHOICES).get(value, str(value)),
    },
))
