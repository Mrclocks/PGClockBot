"""«🎲 تخفیف تصادفی» in the owner and shop bots: the shop's random discounts, a new one, and stop.

The same list, creation and stop as the web «تخفیف تصادفی» page, through ``random_discounts``:
the service validates every value, allows one active discount per shop and makes a repeated
«ثبت» idempotent with the form's request key. Callback data: ``rnd:<view>[:<discount id>]``.
"""

from __future__ import annotations

import html
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.feature_actor import FeatureActor, feature_actor
from app.bot.form_wizard import REQUEST_KEY, BotContext, Choice, Step, Wizard, register_wizard, whole_number
from app.bot.nav_inline import present_nav_panel
from app.bot.shop_marketing_entries import RANDOM_DISCOUNTS_CALLBACK, SHOP_RANDOM_DISCOUNTS_ACTION
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, RandomDiscount
from app.services import bot_feedback_texts as feedback
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_toman
from app.services.numbers import to_fa_digits
from app.services.random_discounts import (
    MAX_AMOUNT,
    MAX_WINDOW_MINUTES,
    RANDOM_DISCOUNTS_PERMISSION,
    RandomDiscountInput,
    create_random_discount,
    random_discount_dashboard,
    random_discount_scope,
    stop_random_discount,
)
from app.services.user_errors import domain_error_text

router = Router(name="random_discount_bot")

ROOT = "rnd"
LIST_LIMIT = 10
TITLE = "🎲 تخفیف تصادفی"
INTRO = "هر خرید یک تخفیف تصادفی در بازه‌ای که می‌دهید می‌گیرد؛ خودکار یا با وارد کردن کد. در هر زمان یک تخفیف فعال است."
MODE_CHOICES = (Choice("automatic", "⚡ خودکار روی همهٔ خریدها"), Choice("code", "🔑 فقط با کد"))
KIND_CHOICES = (Choice("percent", "٪ درصدی"), Choice("amount", "💰 مبلغ ثابت (تومان)"))
STOP_CONFIRM = "⚠️ تخفیف «{title}» متوقف شود؟ خریدهای بعدی دیگر این تخفیف را نمی‌گیرند."


async def _authorize(session: AsyncSession, ctx: BotContext) -> FeatureActor | None:
    return await feature_actor(
        session, ctx, permission=RANDOM_DISCOUNTS_PERMISSION, scope=random_discount_scope,
        shop_action=SHOP_RANDOM_DISCOUNTS_ACTION,
    )


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


def _range_text(discount: RandomDiscount) -> str:
    if discount.reduction_kind == "percent":
        return f"{to_fa_digits(discount.minimum)} تا {to_fa_digits(discount.maximum)} درصد"
    return f"{format_toman(discount.minimum)} تا {format_toman(discount.maximum)}"


def list_view(discounts: list[RandomDiscount], back: str) -> tuple[str, InlineKeyboardMarkup]:
    rows = [
        [_button(f"{'🟢' if d.is_active else '⚪️'} {d.title} · {_range_text(d)}", f"{ROOT}:i:{d.id}")]
        for d in discounts
    ]
    rows.append([_button("➕ تخفیف تازه", f"wz:{CREATE_WIZARD.key}:go")])
    rows.append([kb.back_button(None, back)])
    body = html.escape(INTRO) if discounts else f"{html.escape(INTRO)}\n\nهنوز تخفیفی نساخته‌اید."
    return f"<b>{TITLE}</b>\n{body}", InlineKeyboardMarkup(inline_keyboard=rows)


def item_view(discount: RandomDiscount) -> tuple[str, InlineKeyboardMarkup]:
    lines = [
        f"<b>🎲 {html.escape(discount.title)}</b>",
        f"وضعیت: {'فعال 🟢' if discount.is_active else 'متوقف ⚪️'}",
        f"نحوهٔ اعمال: {'با کد' if discount.mode == 'code' else 'خودکار'}",
        f"بازه: {_range_text(discount)}",
        f"بازهٔ محافظت از تکرار: {to_fa_digits(discount.window_minutes)} دقیقه",
    ]
    if discount.code:
        lines.append(f"کد: <code>{html.escape(discount.code)}</code>")
    rows = []
    if discount.is_active:
        rows.append([_button("⏹ توقف", f"{ROOT}:x:{discount.id}")])
    rows.append([kb.back_button(None, RANDOM_DISCOUNTS_CALLBACK)])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_view(discount: RandomDiscount) -> tuple[str, InlineKeyboardMarkup]:
    rows = [
        [_button("⏹ بله، متوقف شود", f"{ROOT}:X:{discount.id}")],
        [kb.back_button(None, f"{ROOT}:i:{discount.id}")],
    ]
    return STOP_CONFIRM.format(title=html.escape(discount.title)), InlineKeyboardMarkup(inline_keyboard=rows)


async def _discounts(session: AsyncSession, actor: FeatureActor) -> list[RandomDiscount]:
    return (await random_discount_dashboard(session, actor.staff)).discounts[:LIST_LIMIT]


async def _screen(session: AsyncSession, actor: FeatureActor, parts: list[str]) -> tuple[str, InlineKeyboardMarkup]:
    view = parts[1]
    discount_id = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
    if view == "X":
        await stop_random_discount(session, actor.staff, discount_id)
    discounts = await _discounts(session, actor)
    found = next((d for d in discounts if d.id == discount_id), None)
    if view in {"i", "X"} and found is not None:
        return item_view(found)
    if view == "x" and found is not None and found.is_active:
        return confirm_view(found)
    return list_view(discounts, actor.hub_back)


@router.callback_query(F.data.startswith(f"{ROOT}:"))
async def random_discount_callback(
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


async def open_random_discount_panel(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
    **_kw: Any,
) -> None:
    """Hub leaf for reply navigation (the inline hubs open ``rnd:h`` directly)."""
    ctx = BotContext(db_user=db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    actor = await _authorize(session, ctx)
    if actor is None:
        await message.answer(feedback.NO_ACCESS)
        return
    text, markup = list_view(await _discounts(session, actor), actor.hub_back)
    await present_nav_panel(message, text=text, inline=markup, state=state)


# ---- new discount form ---------------------------------------------------------------------------


def _title(raw: str) -> str:
    text = raw.strip()
    if not 1 <= len(text) <= 128:
        raise ValueError("عنوان باید بین ۱ تا ۱۲۸ نویسه باشد")
    return text


def _code(raw: str) -> str:
    return "".join(raw.split()).upper()


async def _create(session: AsyncSession, actor: FeatureActor, values: dict[str, Any]) -> str:
    data = RandomDiscountInput(
        title=str(values.get("title") or ""),
        mode=str(values.get("mode") or ""),
        reduction_kind=str(values.get("kind") or ""),
        minimum=int(values.get("minimum") or 0),
        maximum=int(values.get("maximum") or 0),
        step=int(values.get("step") or 1),
        window_minutes=int(values.get("window") or 0),
        code=values.get("code") if values.get("mode") == "code" else None,
        request_key=str(values.get(REQUEST_KEY) or ""),
    )
    try:
        discount = await create_random_discount(session, actor.staff, data)
    except ValueError:
        await rollback_quiet(session)
        raise
    return f"تخفیف «{html.escape(discount.title)}» فعال شد."


CREATE_WIZARD = register_wizard(Wizard(
    key="rnd_new",
    title="تخفیف تصادفی تازه",
    intro="یک تخفیف فعال در هر زمان؛ اگر تخفیفی فعال است اول آن را متوقف کنید.",
    steps=(
        Step("title", "عنوان", "عنوان تخفیف را بفرستید (فقط برای شما و گزارش‌ها).", parse=_title),
        Step("mode", "نحوهٔ اعمال", "تخفیف چطور اعمال شود؟", choices=MODE_CHOICES),
        Step("code", "کد", "کد تخفیف را بفرستید (حروف انگلیسی، عدد، خط تیره یا زیرخط).", parse=_code,
             when=lambda v: v.get("mode") == "code"),
        Step("kind", "نوع", "نوع تخفیف:", choices=KIND_CHOICES),
        Step("minimum", "حداقل", "حداقل تخفیف را بفرستید (درصد یا تومان، بسته به نوع).",
             parse=whole_number("حداقل تخفیف", 1, MAX_AMOUNT)),
        Step("maximum", "حداکثر", "حداکثر تخفیف را بفرستید.", parse=whole_number("حداکثر تخفیف", 1, MAX_AMOUNT)),
        Step("step", "گام مبلغ", "گام مبلغ را بفرستید (مثلاً ۱۰۰۰ تا مبلغ‌ها رُند باشند).",
             parse=whole_number("گام مبلغ", 1, MAX_AMOUNT), when=lambda v: v.get("kind") == "amount"),
        Step("window", "بازهٔ محافظت", f"تا چند دقیقه یک مشتری با چند سفارش پشت هم تخفیف تازه نگیرد؟ (۱ تا {to_fa_digits(MAX_WINDOW_MINUTES)})",
             parse=whole_number("بازهٔ محافظت", 1, MAX_WINDOW_MINUTES)),
    ),
    authorize=_authorize,
    submit=_create,
    back=lambda _actor: RANDOM_DISCOUNTS_CALLBACK,
    labels={
        "mode": lambda value: dict((c.value, c.label) for c in MODE_CHOICES).get(value, str(value)),
        "kind": lambda value: dict((c.value, c.label) for c in KIND_CHOICES).get(value, str(value)),
    },
))
