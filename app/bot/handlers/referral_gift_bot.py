"""«🎁 هدیهٔ دعوت» in the owner and shop bots: the invite gift settings and the gifts that need a decision.

The same settings and decisions as the web «هدیهٔ دعوت» page, through the same services: settings
are saved with ``save_settings`` (a service gift's plan must be one the shop can give now) and a
decision with ``resolve_grant``, which is an atomic claim, so a repeated tap or two staff deciding
at once change nothing the second time. Callback data: ``rfg:<view>[:<grant id>]``.
"""

from __future__ import annotations

import html
from dataclasses import replace
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.feature_actor import FeatureActor, feature_actor
from app.bot.form_wizard import BotContext, Choice, Step, Wizard, register_wizard, start_callback
from app.bot.nav_input import zero_answer
from app.bot.nav_inline import present_nav_panel
from app.bot.shop_marketing_entries import REFERRAL_GIFTS_CALLBACK, SHOP_REFERRAL_GIFTS_ACTION
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.formatting import format_number, format_toman
from app.services.gift_plans import gift_plan_choices, gift_plan_names
from app.services.numbers import to_fa_digits
from app.services.referral_gift_settings import (
    KIND_DURATION,
    KIND_SERVICE,
    KIND_UNITS,
    KIND_VOLUME,
    MAX_AMOUNT,
    MAX_EXPIRE_DAYS,
    MAX_HOLD_HOURS,
    MAX_MIN_ORDER,
    MAX_MONTHLY_CAP,
    REFERRAL_GIFT_PERMISSION,
    GiftSide,
    ReferralGiftSettings,
    bounded_int,
    load_settings,
    referral_gift_scope,
    save_settings,
)
from app.services.reward_grant_review import OUTCOME_APPLIED, OUTCOME_RETURNED, grant_counts, list_grants, resolve_grant
from app.services.reward_grants import SOURCE_LABELS, grant_amount_label
from app.services.staff_audit import actor_from_staff
from app.services.user_errors import domain_error_text

router = Router(name="referral_gift_bot")

ROOT = "rfg"
REVIEW_LIMIT = 10
TITLE = "🎁 هدیهٔ دعوت"
INTRO = (
    "دعوت‌کننده و دوست دعوت‌شده بعد از اولین خرید دوست (یا با «هدیه هنگام عضویت»، همان موقع عضویت) "
    "حجم، روز یا یک سرویس هدیه می‌گیرند."
)
SIDES: dict[str, str] = {"inviter": "دعوت‌کننده", "invitee": "دوست دعوت‌شده"}
KIND_CHOICES = (
    Choice(KIND_VOLUME, "📦 حجم (گیگابایت)"),
    Choice(KIND_DURATION, "📅 زمان (روز)"),
    Choice(KIND_SERVICE, "🎁 یک سرویس از پلن‌ها"),
)
NO_GIFT = Choice("0", "بدون هدیه")
DECISIONS: dict[str, tuple[str, str]] = {
    "a": (OUTCOME_APPLIED, "✅ روی سرویس اعمال شده"),
    "b": (OUTCOME_RETURNED, "↩️ اعمال نشده؛ به مشتری برگردد"),
}
DECISION_HELP = (
    "اول سرویس را در پاسارگارد ببینید. اگر هدیه روی آن نشسته «اعمال شده» را بزنید؛ "
    "اگر ننشسته «اعمال نشده» تا مشتری دوباره بتواند از آن استفاده کند."
)


async def _authorize(session: AsyncSession, ctx: BotContext) -> FeatureActor | None:
    return await feature_actor(
        session, ctx, permission=REFERRAL_GIFT_PERMISSION, scope=referral_gift_scope,
        shop_action=SHOP_REFERRAL_GIFTS_ACTION,
    )


def _context(db_user: BotUser, is_reseller_bot: bool, reseller_owner_id: int | None) -> BotContext:
    return BotContext(db_user=db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)


def _side_text(side: GiftSide, plan_names: dict[int, str]) -> str:
    if side.amount <= 0:
        return "بدون هدیه"
    if side.kind == KIND_SERVICE:
        return f"سرویس «{plan_names.get(side.amount, f'#{side.amount}')}»"
    return f"{to_fa_digits(side.amount)} {KIND_UNITS[side.kind]}"


def home_view(settings: ReferralGiftSettings, plan_names: dict[int, str], review: int, back: str) -> tuple[str, InlineKeyboardMarkup]:
    lines = [
        f"<b>{TITLE}</b>",
        html.escape(INTRO),
        "",
        f"وضعیت: {'روشن ✅' if settings.enabled else 'خاموش ⏸'}",
        f"هدیهٔ دعوت‌کننده: {html.escape(_side_text(settings.inviter, plan_names))}",
        f"هدیهٔ دوست: {html.escape(_side_text(settings.invitee, plan_names))}",
        f"هدیه هنگام عضویت: {'بله' if settings.on_signup else 'نه، بعد از اولین خرید'}",
        f"حداقل خرید: {format_toman(settings.min_order_amount) if settings.min_order_amount else 'ندارد'}",
        f"دورهٔ انتظار: {to_fa_digits(settings.hold_hours)} ساعت",
        f"مهلت استفاده: {to_fa_digits(settings.expire_days)} روز",
        f"سقف ماهانهٔ هر دعوت‌کننده: {to_fa_digits(settings.monthly_cap)}",
    ]
    rows = [
        # Switches carry the state they set, so a repeated tap changes nothing the second time.
        [_button("⏸ خاموش کن" if settings.enabled else "▶️ روشن کن", f"{ROOT}:en:{0 if settings.enabled else 1}")],
        [_button("✏️ هدیهٔ دعوت‌کننده", start_callback(INVITER_WIZARD)), _button("✏️ هدیهٔ دوست", start_callback(INVITEE_WIZARD))],
        [_button(f"{'✅' if settings.on_signup else '⬜️'} هدیه هنگام عضویت", f"{ROOT}:sg:{0 if settings.on_signup else 1}")],
        [_button("🔢 حداقل خرید", start_callback(NUMBER_WIZARDS['min_order'])),
         _button("⏳ دورهٔ انتظار", start_callback(NUMBER_WIZARDS['hold_hours']))],
        [_button("📅 مهلت استفاده", start_callback(NUMBER_WIZARDS['expire_days'])),
         _button("🔁 سقف ماهانه", start_callback(NUMBER_WIZARDS['monthly_cap']))],
        [_button(f"🧾 نیاز به بررسی ({format_number(review)})", f"{ROOT}:r")],
        [kb.back_button(None, back)],
    ]
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


async def _home(session: AsyncSession, actor: FeatureActor) -> tuple[str, InlineKeyboardMarkup]:
    settings = await load_settings(session, actor.shop_id)
    plan_ids = {side.amount for side in (settings.inviter, settings.invitee) if side.kind == KIND_SERVICE and side.amount}
    counts = await grant_counts(session, actor.shop_id)
    return home_view(settings, await gift_plan_names(session, plan_ids), counts["review"], actor.hub_back)


def review_view(rows: list, back: str) -> tuple[str, InlineKeyboardMarkup]:
    buttons = [
        [_button(f"#{row.grant.id} · {row.customer} · {grant_amount_label(row.grant)}", f"{ROOT}:g:{row.grant.id}")]
        for row in rows
    ]
    buttons.append([kb.back_button(None, back)])
    body = "هدیه‌هایی که نتیجهٔ اعمالشان روی پنل معلوم نیست؛ یکی را باز کنید." if rows else "هدیه‌ای نیاز به بررسی ندارد."
    return f"<b>🧾 هدیه‌های نیازمند بررسی</b>\n{body}", InlineKeyboardMarkup(inline_keyboard=buttons)


def grant_view(row: Any) -> tuple[str, InlineKeyboardMarkup]:
    grant = row.grant
    lines = [
        f"<b>🎁 هدیهٔ #{grant.id}</b>",
        f"مشتری: {html.escape(row.customer)}",
        f"هدیه: {html.escape(grant_amount_label(grant))}",
        f"منبع: {html.escape(SOURCE_LABELS.get(grant.source, grant.source))}",
        f"سرویس: <code>{html.escape(row.service or '—')}</code>",
        "",
        html.escape(DECISION_HELP),
    ]
    rows = [[_button(label, f"{ROOT}:{code}:{grant.id}")] for code, (_outcome, label) in DECISIONS.items()]
    rows.append([kb.back_button(None, f"{ROOT}:r")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def _review_rows(session: AsyncSession, actor: FeatureActor) -> list:
    return (await list_grants(session, actor.shop_id, filter_name="review"))[:REVIEW_LIMIT]


async def _switch(session: AsyncSession, actor: FeatureActor, field: str, target: str) -> None:
    if target not in {"0", "1"}:
        raise ValueError(feedback.INVALID)
    settings = await load_settings(session, actor.shop_id)
    await save_settings(session, actor.shop_id, replace(settings, **{field: target == "1"}))


async def _screen(
    session: AsyncSession, actor: FeatureActor, parts: list[str]
) -> tuple[str, InlineKeyboardMarkup] | str:
    """The screen a callback leads to, or the alert text of a decision that was recorded."""
    view = parts[1]
    if view in {"en", "sg"}:
        await _switch(session, actor, "enabled" if view == "en" else "on_signup", parts[2] if len(parts) > 2 else "")
        return await _home(session, actor)
    if view == "h":
        return await _home(session, actor)
    rows = await _review_rows(session, actor)
    if view == "r":
        return review_view(rows, REFERRAL_GIFTS_CALLBACK)
    grant_id = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
    if view in DECISIONS:
        await resolve_grant(
            session, actor.shop_id, grant_id, outcome=DECISIONS[view][0],
            actor=actor_from_staff(actor.staff, shop_id=actor.shop_id),
        )
        return "تصمیم هدیه ثبت شد"
    row = next((row for row in rows if row.grant.id == grant_id), None)
    if view == "g" and row is not None:
        return grant_view(row)
    return review_view(rows, REFERRAL_GIFTS_CALLBACK)


@router.callback_query(F.data.startswith(f"{ROOT}:"))
async def referral_gift_callback(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    actor = await _authorize(session, _context(db_user, is_reseller_bot, reseller_owner_id))
    if actor is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    try:
        screen = await _screen(session, actor, (callback.data or "").split(":"))
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    if isinstance(screen, str):
        await callback.answer(screen, show_alert=True)
        screen = review_view(await _review_rows(session, actor), REFERRAL_GIFTS_CALLBACK)
    else:
        await callback.answer()
    if callback.message:
        await safe_edit_text(callback.message, screen[0], reply_markup=screen[1])


async def open_referral_gift_panel(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
    **_kw: Any,
) -> None:
    """Hub leaf for reply navigation (the inline hubs open ``rfg:h`` directly)."""
    actor = await _authorize(session, _context(db_user, is_reseller_bot, reseller_owner_id))
    if actor is None:
        await message.answer(feedback.NO_ACCESS)
        return
    text, markup = await _home(session, actor)
    await present_nav_panel(message, text=text, inline=markup, state=state)


# ---- forms ---------------------------------------------------------------------------------------


async def _plan_choices(session: AsyncSession, actor: FeatureActor, _values: dict[str, Any]) -> list[Choice]:
    plans = await gift_plan_choices(session, actor.shop_id)
    return [NO_GIFT, *(Choice(str(plan.id), plan.name) for plan in plans)]


def _side_wizard(side: str, key: str) -> Wizard:
    label = SIDES[side]

    def parse_amount(raw: str, *, kind: str) -> int:
        return bounded_int(raw, label=f"هدیهٔ {label}", upper=MAX_AMOUNT[kind])

    async def submit(session: AsyncSession, actor: FeatureActor, values: dict[str, Any]) -> str:
        kind = str(values.get("kind") or KIND_VOLUME)
        raw = values.get("plan") if kind == KIND_SERVICE else values.get(f"amount_{kind}")
        amount = bounded_int(raw, label=f"هدیهٔ {label}", upper=MAX_AMOUNT.get(kind, 0))
        settings = await load_settings(session, actor.shop_id)
        await save_settings(session, actor.shop_id, replace(settings, **{side: GiftSide(kind, amount)}))
        return f"هدیهٔ {label} ذخیره شد."

    return register_wizard(Wizard(
        key=key,
        title=f"هدیهٔ {label}",
        steps=(
            Step("kind", "نوع هدیه", "نوع هدیه را انتخاب کنید:", choices=KIND_CHOICES),
            Step(f"amount_{KIND_VOLUME}", "حجم (گیگابایت)", f"چند گیگابایت؟ (۰ = بدون هدیه، حداکثر {to_fa_digits(MAX_AMOUNT[KIND_VOLUME])})",
                 parse=lambda raw: parse_amount(raw, kind=KIND_VOLUME), when=lambda v: v.get("kind") == KIND_VOLUME,
                 quick=(zero_answer("بدون هدیه"),)),
            Step(f"amount_{KIND_DURATION}", "زمان (روز)", f"چند روز؟ (۰ = بدون هدیه، حداکثر {to_fa_digits(MAX_AMOUNT[KIND_DURATION])})",
                 parse=lambda raw: parse_amount(raw, kind=KIND_DURATION), when=lambda v: v.get("kind") == KIND_DURATION,
                 quick=(zero_answer("بدون هدیه"),)),
            Step("plan", "پلن", "پلن سرویس هدیه را انتخاب کنید:", load_choices=_plan_choices,
                 when=lambda v: v.get("kind") == KIND_SERVICE),
        ),
        authorize=_authorize,
        submit=submit,
        back=lambda _actor: REFERRAL_GIFTS_CALLBACK,
    ))


INVITER_WIZARD = _side_wizard("inviter", "rfg_in")
INVITEE_WIZARD = _side_wizard("invitee", "rfg_ie")

# Number settings: (field of ReferralGiftSettings, label, upper bound, unit).
_NUMBER_FIELDS: dict[str, tuple[str, str, int, str]] = {
    "min_order": ("min_order_amount", "حداقل خرید", MAX_MIN_ORDER, "تومان؛ ۰ = بدون حداقل"),
    "hold_hours": ("hold_hours", "دورهٔ انتظار", MAX_HOLD_HOURS, "ساعت؛ بعد از آن هدیه آمادهٔ استفاده می‌شود"),
    "expire_days": ("expire_days", "مهلت استفاده", MAX_EXPIRE_DAYS, "روز؛ دست‌کم ۱"),
    "monthly_cap": ("monthly_cap", "سقف ماهانهٔ هر دعوت‌کننده", MAX_MONTHLY_CAP, "هدیه در ماه"),
}

_NUMBER_QUICK = {"min_order": (zero_answer("بدون حداقل"),)}


def _number_wizard(name: str) -> Wizard:
    field, label, upper, unit = _NUMBER_FIELDS[name]

    def parse(raw: str) -> int:
        value = bounded_int(raw, label=label, upper=upper)
        if field == "expire_days" and value < 1:
            raise ValueError("«مهلت استفاده» باید دست‌کم یک روز باشد")
        return value

    async def submit(session: AsyncSession, actor: FeatureActor, values: dict[str, Any]) -> str:
        settings = await load_settings(session, actor.shop_id)
        await save_settings(session, actor.shop_id, replace(settings, **{field: parse(str(values.get("value")))}))
        return f"«{label}» ذخیره شد."

    return register_wizard(Wizard(
        key=f"rfg_{name[:4]}",
        title=label,
        steps=(Step("value", label, f"{label} را بفرستید ({unit}، حداکثر {to_fa_digits(upper)}).", parse=parse,
                    quick=_NUMBER_QUICK.get(name, ())),),
        authorize=_authorize,
        submit=submit,
        back=lambda _actor: REFERRAL_GIFTS_CALLBACK,
    ))


NUMBER_WIZARDS: dict[str, Wizard] = {name: _number_wizard(name) for name in _NUMBER_FIELDS}

