"""Editing the loyalty club from the owner and shop bots: rules, rewards, tiers and wheel prizes.

Reached from the club's existing manage screens («📐 قوانین امتیاز», «🎁 جوایز باشگاه», «🏅 سطوح»,
«⚙️ تنظیمات»). Each change goes through ``loyalty_edits`` inside the manager's scope from
``resolve_loyalty_manage_scope`` (the platform on the main bot, the shop on its own bot); tiers are
platform-wide, so only the platform manages them. Switches carry the value they set.
Callback data: ``lye:<view>[:<id>[:<arg>[:<arg>]]]``.
"""

from __future__ import annotations

import html
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.form_wizard import (
    BotContext,
    Choice,
    Step,
    Wizard,
    register_wizard,
    start_callback,
    start_wizard,
    whole_number,
)
from app.bot.nav_input import QuickAnswer, zero_answer
from app.bot.handlers.loyalty import resolve_loyalty_manage_scope
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, LoyaltyReward, LoyaltyTier, LuckyWheelPrize, PointsRule
from app.services import bot_feedback_texts as feedback
from app.services import loyalty_edits as edits
from app.services.db_safe import rollback_quiet
from app.services.gift_plans import gift_plan_choices
from app.services.loyalty import EVENT_LABELS, REWARD_TYPE_LABELS
from app.services.lucky_wheel import PRIZE_TYPE_LABELS, archive_prize
from app.services.numbers import to_fa_digits
from app.services.prize_gifts import PRIZE_SERVICE, typed_prize_value
from app.services.user_errors import domain_error_text

router = Router(name="loyalty_edit_bot")

ROOT = "lye"
LIST_LIMIT = 30
RULES_BACK = "loyadm:rules"
REWARDS_BACK = "loyadm:rewards"
TIERS_BACK = "nv:adm:loy:tiers"
PRIZES_BACK = "loyadm:settings"
ON_OFF = {True: "فعال ✅", False: "خاموش ⛔️"}
ARCHIVE_NOTE = "از فهرست مشتری‌ها برداشته می‌شود؛ سابقهٔ دریافت‌های قبلی می‌ماند."


@dataclass(frozen=True, slots=True)
class LoyaltyActor:
    scope: int | None
    can_tiers: bool


async def _authorize(session: AsyncSession, ctx: BotContext) -> LoyaltyActor | None:
    found = await resolve_loyalty_manage_scope(
        session, ctx.db_user, is_reseller_bot=ctx.is_reseller_bot, reseller_owner_id=ctx.reseller_owner_id
    )
    return LoyaltyActor(scope=found[0], can_tiers=found[1]) if found else None


async def _authorize_tiers(session: AsyncSession, ctx: BotContext) -> LoyaltyActor | None:
    actor = await _authorize(session, ctx)
    return actor if actor is not None and actor.can_tiers else None


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


def _markup(rows: list[list[InlineKeyboardButton]], back: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[*rows, [kb.back_button(None, back)]])


def _switch(label: str, on: bool, data: str) -> InlineKeyboardButton:
    """A switch showing the current state; its callback (``data`` + target) sets the opposite."""
    return _button(f"{'✅' if on else '⬜️'} {label}", f"{data}:{0 if on else 1}")


def _owned(model: Any, scope: int | None) -> Any:
    return model.reseller_id.is_(None) if scope is None else model.reseller_id == int(scope)


async def _rows(session: AsyncSession, model: Any, *conditions: Any) -> list[Any]:
    query = select(model).where(*conditions).order_by(model.sort_order, model.id).limit(LIST_LIMIT)
    return list((await session.scalars(query)).all())


async def _one(session: AsyncSession, model: Any, row_id: int, *conditions: Any) -> Any:
    return await session.scalar(select(model).where(model.id == row_id, *conditions))


# ---- field forms -------------------------------------------------------------------------------

FieldSaver = Callable[[AsyncSession, LoyaltyActor, int, Any], Awaitable[None]]


def _number_form(key: str, table: dict[str, tuple[str, int, int]], field: str, back: str, save: FieldSaver,
                 *, tiers: bool = False) -> Wizard:
    label, low, high = table[field]
    meaning = edits.ZERO_MEANINGS.get(field)
    return _field_form(key, label, f"{label} را بفرستید ({to_fa_digits(low)} تا {to_fa_digits(high)}).",
                       whole_number(label, low, high), back, save, tiers=tiers,
                       quick=(zero_answer(meaning),) if meaning else ())


def _name_form(key: str, label: str, back: str, save: FieldSaver, *, tiers: bool = False) -> Wizard:
    return _field_form(key, label, f"{label} تازه را بفرستید.", lambda raw: edits.clean_name(raw), back, save, tiers=tiers)


def _field_form(key: str, label: str, prompt: str, parse: Callable[[str], Any], back: str, save: FieldSaver,
                *, tiers: bool, quick: tuple[QuickAnswer, ...] = ()) -> Wizard:
    async def submit(session: AsyncSession, actor: LoyaltyActor, values: dict[str, Any]) -> str:
        try:
            await save(session, actor, int(values.get("id") or 0), values["value"])
        except ValueError:
            await rollback_quiet(session)
            raise
        return f"«{html.escape(label)}» ذخیره شد."

    return register_wizard(Wizard(
        key=key, title=label, steps=(Step("value", label, prompt, parse=parse, quick=quick),),
        authorize=_authorize_tiers if tiers else _authorize, submit=submit, back=lambda _actor: back,
    ))


def _rule_number(field: str) -> FieldSaver:
    return lambda s, a, i, v: edits.set_rule_number(s, a.scope, i, field, v)


def _reward_number(field: str) -> FieldSaver:
    return lambda s, a, i, v: edits.set_reward_number(s, a.scope, i, field, v)


def _tier_number(field: str) -> FieldSaver:
    return lambda s, _a, i, v: edits.set_tier_number(s, i, field, v)


def _prize_number(field: str) -> FieldSaver:
    return lambda s, a, i, v: edits.set_prize_number(s, a.scope, i, field, v)


RULE_FORMS: dict[str, Wizard] = {
    code: _number_form(f"lyr_{code}", edits.RULE_NUMBERS, field, f"{ROOT}:r", _rule_number(field))
    for code, field in {"a": "amount", "t": "min_purchase_toman", "g": "min_purchase_gb",
                        "c": "cooldown_hours", "m": "max_reward"}.items()
}
REWARD_FORMS: dict[str, Wizard] = {
    "n": _name_form("lyw_n", "نام جایزه", f"{ROOT}:w", lambda s, a, i, v: edits.set_reward_name(s, a.scope, i, v)),
    "c": _number_form("lyw_c", edits.REWARD_NUMBERS, "points_cost", f"{ROOT}:w", _reward_number("points_cost")),
    "v": _number_form("lyw_v", edits.REWARD_NUMBERS, "reward_value", f"{ROOT}:w", _reward_number("reward_value")),
}
TIER_FORMS: dict[str, Wizard] = {
    "n": _name_form("lyt_n", "نام سطح", f"{ROOT}:t", lambda s, _a, i, v: edits.set_tier_name(s, i, v), tiers=True),
    **{code: _number_form(f"lyt_{code}", edits.TIER_NUMBERS, field, f"{ROOT}:t", _tier_number(field), tiers=True)
       for code, field in {"l": "min_points", "h": "max_points", "x": "multiplier_percent"}.items()},
}
PRIZE_FORMS: dict[str, Wizard] = {
    "l": _name_form("lyp_l", "عنوان جایزه", f"{ROOT}:p", lambda s, a, i, v: edits.set_prize_label(s, a.scope, i, v)),
    "v": _number_form("lyp_v", edits.PRIZE_NUMBERS, "prize_value", f"{ROOT}:p", _prize_number("prize_value")),
    "w": _number_form("lyp_w", edits.PRIZE_NUMBERS, "weight", f"{ROOT}:p", _prize_number("weight")),
}
FORMS: dict[str, dict[str, Wizard]] = {"re": RULE_FORMS, "we": REWARD_FORMS, "te": TIER_FORMS, "pe": PRIZE_FORMS}


# ---- new reward / prize forms ------------------------------------------------------------------


async def _plan_choices(session: AsyncSession, actor: LoyaltyActor, _values: dict[str, Any]) -> list[Choice]:
    return [Choice(str(plan.id), plan.name) for plan in await gift_plan_choices(session, actor.scope)]


def _value_steps(types: dict[str, str]) -> tuple[Step, ...]:
    choices = tuple(Choice(key, label) for key, label in types.items())
    return (
        Step("type", "نوع جایزه", "نوع جایزه:", choices=choices),
        Step("value", "مقدار", "مقدار جایزه را بفرستید (گیگ، روز، تومان، درصد یا امتیاز؛ بسته به نوع).",
             parse=whole_number("مقدار جایزه", 1, edits.MAX_PRIZE_VALUE),
             when=lambda v: v.get("type") not in {PRIZE_SERVICE, "none"}),
        Step("plan", "پلن", "پلن سرویس هدیه:", load_choices=_plan_choices, when=lambda v: v.get("type") == PRIZE_SERVICE),
    )


def _picked_value(values: dict[str, Any]) -> int:
    raw = values.get("plan") if values.get("type") == PRIZE_SERVICE else values.get("value")
    return int(raw or 0)


async def _create_reward(session: AsyncSession, actor: LoyaltyActor, values: dict[str, Any]) -> str:
    data = edits.RewardInput(name=str(values.get("name") or ""), reward_type=str(values.get("type") or ""),
                             reward_value=_picked_value(values), points_cost=int(values.get("cost") or 0))
    try:
        reward = await edits.create_reward(session, actor.scope, data)
    except ValueError:
        await rollback_quiet(session)
        raise
    return f"جایزهٔ «{html.escape(reward.name)}» اضافه شد."


async def _create_prize(session: AsyncSession, actor: LoyaltyActor, values: dict[str, Any]) -> str:
    data = edits.PrizeInput(label=str(values.get("name") or ""), prize_type=str(values.get("type") or ""),
                            prize_value=_picked_value(values), weight=int(values.get("weight") or 0))
    try:
        prize = await edits.create_prize(session, actor.scope, data)
    except ValueError:
        await rollback_quiet(session)
        raise
    return f"جایزهٔ چرخ «{html.escape(prize.label)}» اضافه شد."


NEW_REWARD = register_wizard(Wizard(
    key="lyw_new", title="جایزهٔ تازهٔ باشگاه",
    intro="محدودیت تعداد، حداقل خرید و انقضای کوپن را بعداً از وب‌پنل می‌توانید تنظیم کنید.",
    steps=(
        Step("name", "نام", "نام جایزه را بفرستید.", parse=lambda raw: edits.clean_name(raw)),
        *_value_steps(REWARD_TYPE_LABELS),
        Step("cost", "هزینه", "چند امتیاز هزینه دارد؟", parse=whole_number("هزینه", 1, edits.MAX_POINTS)),
    ),
    authorize=_authorize, submit=_create_reward, back=lambda _actor: f"{ROOT}:w",
))
NEW_PRIZE = register_wizard(Wizard(
    key="lyp_new", title="جایزهٔ تازهٔ چرخ شانس",
    steps=(
        Step("name", "عنوان", "عنوان جایزه را بفرستید (روی چرخ دیده می‌شود).", parse=lambda raw: edits.clean_name(raw)),
        *_value_steps(PRIZE_TYPE_LABELS),
        Step("weight", "وزن", "وزن (شانس نسبی) جایزه را بفرستید؛ عدد بزرگ‌تر یعنی شانس بیشتر.",
             parse=whole_number("وزن", 1, edits.MAX_WEIGHT)),
    ),
    authorize=_authorize, submit=_create_prize, back=lambda _actor: f"{ROOT}:p",
))


# ---- screens -----------------------------------------------------------------------------------


def rules_view(rules: list[PointsRule]) -> tuple[str, InlineKeyboardMarkup]:
    rows = [[_button(f"{'✅' if r.enabled else '⛔️'} {EVENT_LABELS.get(r.event_key, r.name)}", f"{ROOT}:ri:{r.id}")]
            for r in rules]
    return "<b>📐 ویرایش قوانین امتیاز</b>\nیک قانون را باز کنید.", _markup(rows, RULES_BACK)


def rule_view(rule: PointsRule) -> tuple[str, InlineKeyboardMarkup]:
    per_gb = rule.amount_mode == "per_gb"
    lines = [
        f"<b>📐 {html.escape(rule.name or '')}</b>",
        f"رویداد: {html.escape(EVENT_LABELS.get(rule.event_key, rule.event_key))}",
        f"وضعیت: {ON_OFF[bool(rule.enabled)]}",
        f"امتیاز: {to_fa_digits(int(rule.amount or 0))} {'به‌ازای هر گیگ' if per_gb else '(ثابت)'}",
        f"حداقل خرید: {to_fa_digits(int(rule.min_purchase_toman or 0))} تومان · {to_fa_digits(int(rule.min_purchase_gb or 0))} گیگ",
        f"فاصله تا امتیاز بعدی: {to_fa_digits(int(rule.cooldown_hours or 0))} ساعت",
        f"سقف هر بار: {to_fa_digits(rule.max_reward) if rule.max_reward else 'ندارد'}",
    ]
    rid = rule.id
    rows = [
        [_switch("فعال", bool(rule.enabled), f"{ROOT}:rf:{rid}:e"), _switch("فقط بار اول", bool(rule.first_time_only), f"{ROOT}:rf:{rid}:f")],
        [_button("🔁 ثابت" if per_gb else "🔁 به‌ازای گیگ", f"{ROOT}:rm:{rid}:{'f' if per_gb else 'g'}")],
        [_button("✏️ امتیاز", f"{ROOT}:re:{rid}:a"), _button("✏️ سقف", f"{ROOT}:re:{rid}:m")],
        [_button("✏️ حداقل تومان", f"{ROOT}:re:{rid}:t"), _button("✏️ حداقل گیگ", f"{ROOT}:re:{rid}:g")],
        [_button("✏️ فاصله", f"{ROOT}:re:{rid}:c")],
    ]
    return "\n".join(lines), _markup(rows, f"{ROOT}:r")


def rewards_view(rewards: list[LoyaltyReward]) -> tuple[str, InlineKeyboardMarkup]:
    rows = [[_button(f"{'✅' if r.enabled else '⛔️'} {r.name} · {to_fa_digits(r.points_cost)} امتیاز", f"{ROOT}:wi:{r.id}")]
            for r in rewards]
    rows.append([_button("➕ جایزهٔ تازه", start_callback(NEW_REWARD))])
    return "<b>🎁 ویرایش جوایز باشگاه</b>\nیک جایزه را باز کنید یا جایزهٔ تازه بسازید.", _markup(rows, REWARDS_BACK)


def reward_view(reward: LoyaltyReward) -> tuple[str, InlineKeyboardMarkup]:
    type_label = REWARD_TYPE_LABELS.get(reward.reward_type, reward.reward_type)
    lines = [
        f"<b>🎁 {html.escape(reward.name)}</b>",
        f"جایزه: {html.escape(typed_prize_value(type_label, reward.reward_type, reward.reward_value))}",
        f"هزینه: {to_fa_digits(reward.points_cost)} امتیاز",
        f"وضعیت: {ON_OFF[bool(reward.enabled)]}",
    ]
    wid = reward.id
    edit_row = [_button("✏️ نام", f"{ROOT}:we:{wid}:n"), _button("✏️ هزینه", f"{ROOT}:we:{wid}:c")]
    if reward.reward_type != PRIZE_SERVICE:
        edit_row.append(_button("✏️ مقدار", f"{ROOT}:we:{wid}:v"))
    rows = [[_switch("فعال", bool(reward.enabled), f"{ROOT}:wt:{wid}")], edit_row, [_button("🗄 بایگانی", f"{ROOT}:wx:{wid}")]]
    return "\n".join(lines), _markup(rows, f"{ROOT}:w")


def tiers_view(tiers: list[LoyaltyTier]) -> tuple[str, InlineKeyboardMarkup]:
    rows = [[_button(f"{'✅' if t.enabled else '⛔️'} {t.name}", f"{ROOT}:ti:{t.id}")] for t in tiers]
    return "<b>🏅 ویرایش سطوح باشگاه</b>\nسطوح برای همهٔ فروشگاه‌ها یکی است.", _markup(rows, TIERS_BACK)


def tier_view(tier: LoyaltyTier) -> tuple[str, InlineKeyboardMarkup]:
    top = to_fa_digits(tier.max_points) if tier.max_points is not None else "بی‌سقف"
    lines = [
        f"<b>🏅 {html.escape(tier.name)}</b>",
        f"بازهٔ امتیاز: {to_fa_digits(tier.min_points)} تا {top}",
        f"ضریب امتیاز: {to_fa_digits(int(tier.multiplier_bps or 0) // 100)}٪",
        f"وضعیت: {ON_OFF[bool(tier.enabled)]}",
    ]
    tid = tier.id
    rows = [
        [_switch("فعال", bool(tier.enabled), f"{ROOT}:tt:{tid}")],
        [_button("✏️ نام", f"{ROOT}:te:{tid}:n"), _button("✏️ ضریب", f"{ROOT}:te:{tid}:x")],
        [_button("✏️ حداقل", f"{ROOT}:te:{tid}:l"), _button("✏️ حداکثر", f"{ROOT}:te:{tid}:h")],
    ]
    return "\n".join(lines), _markup(rows, f"{ROOT}:t")


def prizes_view(prizes: list[LuckyWheelPrize]) -> tuple[str, InlineKeyboardMarkup]:
    rows = [[_button(f"{'✅' if p.enabled else '⛔️'} {p.label} · وزن {to_fa_digits(p.weight)}", f"{ROOT}:pi:{p.id}")]
            for p in prizes]
    rows.append([_button("➕ جایزهٔ تازه", start_callback(NEW_PRIZE))])
    return "<b>🎡 جوایز چرخ شانس</b>\nشانس هر جایزه به نسبت وزن آن به جمع وزن‌هاست.", _markup(rows, PRIZES_BACK)


def prize_view(prize: LuckyWheelPrize) -> tuple[str, InlineKeyboardMarkup]:
    type_label = PRIZE_TYPE_LABELS.get(prize.prize_type, prize.prize_type)
    lines = [
        f"<b>🎡 {html.escape(prize.label)}</b>",
        f"جایزه: {html.escape(typed_prize_value(type_label, prize.prize_type, prize.prize_value))}",
        f"وزن: {to_fa_digits(prize.weight)}",
        f"وضعیت: {ON_OFF[bool(prize.enabled)]}",
    ]
    pid = prize.id
    edit_row = [_button("✏️ عنوان", f"{ROOT}:pe:{pid}:l"), _button("✏️ وزن", f"{ROOT}:pe:{pid}:w")]
    if prize.prize_type not in {"none", PRIZE_SERVICE}:
        edit_row.append(_button("✏️ مقدار", f"{ROOT}:pe:{pid}:v"))
    rows = [[_switch("فعال", bool(prize.enabled), f"{ROOT}:pt:{pid}")], edit_row, [_button("🗄 بایگانی", f"{ROOT}:px:{pid}")]]
    return "\n".join(lines), _markup(rows, f"{ROOT}:p")


def archive_confirm(name: str, data: str, back: str) -> tuple[str, InlineKeyboardMarkup]:
    text = f"⚠️ «{html.escape(name)}» بایگانی شود؟ {ARCHIVE_NOTE}"
    return text, _markup([[_button("🗄 بله، بایگانی شود", data)]], back)


# ---- dispatch ----------------------------------------------------------------------------------

Screen = tuple[str, InlineKeyboardMarkup]


def _rule_scope(actor: LoyaltyActor) -> Any:
    return _owned(PointsRule, actor.scope)


async def _rules_screen(session: AsyncSession, actor: LoyaltyActor, row_id: int, args: list[str]) -> Screen:
    return rules_view(await _rows(session, PointsRule, _rule_scope(actor)))


async def _rule_screen(session: AsyncSession, actor: LoyaltyActor, row_id: int, args: list[str]) -> Screen:
    rule = await _one(session, PointsRule, row_id, _rule_scope(actor))
    return rule_view(rule) if rule else await _rules_screen(session, actor, 0, [])


async def _rule_flag(session: AsyncSession, actor: LoyaltyActor, row_id: int, args: list[str]) -> Screen:
    field = {"e": "enabled", "f": "first_time_only"}.get(args[0] if args else "", "")
    await edits.set_rule_flag(session, actor.scope, row_id, field, _target(args, 1))
    return await _rule_screen(session, actor, row_id, [])


async def _rule_mode(session: AsyncSession, actor: LoyaltyActor, row_id: int, args: list[str]) -> Screen:
    mode = {"f": "fixed", "g": "per_gb"}.get(args[0] if args else "", "")
    await edits.set_rule_mode(session, actor.scope, row_id, mode)
    return await _rule_screen(session, actor, row_id, [])


def _reward_scope(actor: LoyaltyActor) -> tuple[Any, Any]:
    return _owned(LoyaltyReward, actor.scope), LoyaltyReward.archived.is_(False)


async def _rewards_screen(session: AsyncSession, actor: LoyaltyActor, row_id: int, args: list[str]) -> Screen:
    return rewards_view(await _rows(session, LoyaltyReward, *_reward_scope(actor)))


async def _reward_screen(session: AsyncSession, actor: LoyaltyActor, row_id: int, args: list[str]) -> Screen:
    reward = await _one(session, LoyaltyReward, row_id, *_reward_scope(actor))
    return reward_view(reward) if reward else await _rewards_screen(session, actor, 0, [])


async def _reward_switch(session: AsyncSession, actor: LoyaltyActor, row_id: int, args: list[str]) -> Screen:
    await edits.set_reward_enabled(session, actor.scope, row_id, _target(args, 0))
    return await _reward_screen(session, actor, row_id, [])


async def _reward_archive_ask(session: AsyncSession, actor: LoyaltyActor, row_id: int, args: list[str]) -> Screen:
    reward = await _one(session, LoyaltyReward, row_id, *_reward_scope(actor))
    if reward is None:
        return await _rewards_screen(session, actor, 0, [])
    return archive_confirm(reward.name, f"{ROOT}:wX:{row_id}", f"{ROOT}:wi:{row_id}")


async def _reward_archive(session: AsyncSession, actor: LoyaltyActor, row_id: int, args: list[str]) -> Screen:
    await edits.archive_reward(session, actor.scope, row_id)
    return await _rewards_screen(session, actor, 0, [])


async def _tiers_screen(session: AsyncSession, actor: LoyaltyActor, row_id: int, args: list[str]) -> Screen:
    return tiers_view(await _rows(session, LoyaltyTier))


async def _tier_screen(session: AsyncSession, actor: LoyaltyActor, row_id: int, args: list[str]) -> Screen:
    tier = await _one(session, LoyaltyTier, row_id)
    return tier_view(tier) if tier else await _tiers_screen(session, actor, 0, [])


async def _tier_switch(session: AsyncSession, actor: LoyaltyActor, row_id: int, args: list[str]) -> Screen:
    await edits.set_tier_enabled(session, row_id, _target(args, 0))
    return await _tier_screen(session, actor, row_id, [])


def _prize_scope(actor: LoyaltyActor) -> tuple[Any, Any]:
    return _owned(LuckyWheelPrize, actor.scope), LuckyWheelPrize.archived.is_(False)


async def _prizes_screen(session: AsyncSession, actor: LoyaltyActor, row_id: int, args: list[str]) -> Screen:
    return prizes_view(await _rows(session, LuckyWheelPrize, *_prize_scope(actor)))


async def _prize_screen(session: AsyncSession, actor: LoyaltyActor, row_id: int, args: list[str]) -> Screen:
    prize = await _one(session, LuckyWheelPrize, row_id, *_prize_scope(actor))
    return prize_view(prize) if prize else await _prizes_screen(session, actor, 0, [])


async def _prize_switch(session: AsyncSession, actor: LoyaltyActor, row_id: int, args: list[str]) -> Screen:
    await edits.set_prize_enabled(session, actor.scope, row_id, _target(args, 0))
    return await _prize_screen(session, actor, row_id, [])


async def _prize_archive_ask(session: AsyncSession, actor: LoyaltyActor, row_id: int, args: list[str]) -> Screen:
    prize = await _one(session, LuckyWheelPrize, row_id, *_prize_scope(actor))
    if prize is None:
        return await _prizes_screen(session, actor, 0, [])
    return archive_confirm(prize.label, f"{ROOT}:pX:{row_id}", f"{ROOT}:pi:{row_id}")


async def _prize_archive(session: AsyncSession, actor: LoyaltyActor, row_id: int, args: list[str]) -> Screen:
    if not await archive_prize(session, row_id, reseller_id=actor.scope):
        raise ValueError("جایزه پیدا نشد")
    return await _prizes_screen(session, actor, 0, [])


def _target(args: list[str], index: int) -> bool:
    if len(args) <= index or args[index] not in {"0", "1"}:
        raise ValueError(feedback.INVALID)
    return args[index] == "1"


ScreenFn = Callable[[AsyncSession, LoyaltyActor, int, list[str]], Awaitable[Screen]]
SCREENS: dict[str, ScreenFn] = {
    "r": _rules_screen, "ri": _rule_screen, "rf": _rule_flag, "rm": _rule_mode,
    "w": _rewards_screen, "wi": _reward_screen, "wt": _reward_switch, "wx": _reward_archive_ask, "wX": _reward_archive,
    "t": _tiers_screen, "ti": _tier_screen, "tt": _tier_switch,
    "p": _prizes_screen, "pi": _prize_screen, "pt": _prize_switch, "px": _prize_archive_ask, "pX": _prize_archive,
}
TIER_VIEWS = frozenset({"t", "ti", "tt", "te"})


def _parse(data: str) -> tuple[str, int, list[str]]:
    parts = data.split(":")
    view = parts[1] if len(parts) > 1 else ""
    row_id = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() and len(parts[2]) <= 9 else 0
    return view, row_id, parts[3:]


@router.callback_query(F.data.startswith(f"{ROOT}:"))
async def loyalty_edit_callback(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    ctx = BotContext(db_user=db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    actor = await _authorize(session, ctx)
    view, row_id, args = _parse(callback.data or "")
    if actor is None or (view in TIER_VIEWS and not actor.can_tiers):
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    form = FORMS.get(view, {}).get(args[0] if args else "")
    if form is not None:
        await callback.answer()
        await start_wizard(callback, state, session, wizard=form, actor=actor, initial={"id": row_id})
        return
    screen = SCREENS.get(view)
    if screen is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    try:
        text, markup = await screen(session, actor, row_id, args)
    except ValueError as exc:
        await rollback_quiet(session)
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    await callback.answer()
    if callback.message:
        await safe_edit_text(callback.message, text, reply_markup=markup)
