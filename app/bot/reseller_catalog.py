"""The owner's plans for representatives in the bot: categories first, then the plans of one.

The steps, texts and buttons are those of the customers' shop: a category's description is shown with it, a single
category opens on its plans, and rows follow the same columns.
"""

from __future__ import annotations

import html

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.config import get_settings
from app.db.models import PlanCategory, ResellerPlan
from app.services import bot_feedback_texts as feedback
from app.services.billing import BILLING_MODE_FIXED, BILLING_MODE_PAYG
from app.services.catalog_descriptions import category_picker_body, category_plans_body, with_category_intro, with_descriptions
from app.services.formatting import format_message, format_toman
from app.services.plan_categories import (
    reseller_categories_for_menu,
    reseller_plans_in_category,
    single_menu_category,
    uncategorized_reseller_plans,
)
from app.services.resellers import list_active_reseller_plans, reseller_plan_mode_of

HOME = "resapply:home"
CATEGORY = "resapply:cat:"
OTHERS = "سایر"
TITLE = "درخواست نمایندگی"
PICK_MODE = (
    "ابتدا <b>نوع پلن</b> را انتخاب کنید:\n"
    "• <b>ثابت</b> — اشتراک با قیمت ثابت\n"
    "• <b>پلن مصرفی</b> — پرداخت بر اساس مصرف ترافیک"
)
Screen = tuple[str, InlineKeyboardMarkup]


def _mode_buttons(plans: list[ResellerPlan], ui: dict) -> list[InlineKeyboardButton]:
    """The two kinds of plans, for an owner who has made no category."""
    buttons = []
    for mode, label, style in ((BILLING_MODE_FIXED, "ثابت", "plan_res_fixed"), (BILLING_MODE_PAYG, "مصرفی", "plan_res_payg")):
        if count := sum(1 for plan in plans if reseller_plan_mode_of(plan) == mode):
            buttons.append(kb._ikb(
                f"{label} — {count} پلن", callback_data=f"resapply:mode:{mode}", style=kb._style(ui, style, fallback="primary")
            ))
    return buttons


def plan_list_keyboard(
    plans: list[ResellerPlan], *, back_callback: str, ui: dict, categories: dict[int, object] | None = None
) -> InlineKeyboardMarkup:
    """The plans of one category or kind, and one way back."""
    known = categories or {}
    currency = get_settings().currency
    buttons = []
    for plan in plans:
        mode = reseller_plan_mode_of(plan)
        price = format_toman(plan.price, currency) if plan.price else "رایگان"
        rate = int(plan.price_per_gb or 0) if mode == BILLING_MODE_PAYG else 0
        category = known.get(int(plan.category_id)) if plan.category_id is not None else None
        buttons.append(kb._ikb(
            f"{plan.name} — {price}" + (f" · {format_toman(rate, currency)}/گیگابایت" if rate else ""),
            callback_data=f"resapply:plan:{plan.id}",
            style=kb._plan_row_style(ui, plan, kind=mode, audience="resellers", category=category),
            icon_custom_emoji_id=kb.category_icon_for(plan, known),
        ))
    return InlineKeyboardMarkup(inline_keyboard=[*kb.plan_rows(buttons, ui), [kb.back_button(ui, back_callback)]])


def _lone_category(categories: list[PlanCategory], plans: list[ResellerPlan]) -> PlanCategory | None:
    return single_menu_category(categories, include_uncategorized=bool(uncategorized_reseller_plans(plans)))


def _lone_screen(category: PlanCategory, plans: list[ResellerPlan], ui: dict) -> Screen:
    own = reseller_plans_in_category(plans, int(category.id))
    text = with_category_intro(category, with_descriptions(feedback.PICK_PLAN_BELOW, own))
    markup = plan_list_keyboard(own, back_callback="menu:home", ui=ui, categories={int(category.id): category})
    return format_message(TITLE, text), markup


async def apply_home(session: AsyncSession, ui: dict) -> Screen:
    """The first step; the caller has checked that there are plans."""
    plans = await list_active_reseller_plans(session)
    categories = await reseller_categories_for_menu(session, reseller_plans=plans)
    if (only := _lone_category(categories, plans)) is not None:
        return _lone_screen(only, plans, ui)
    if categories:
        text = category_picker_body(categories)
        rows = kb.category_rows(
            ui, categories, prefix=CATEGORY, include_uncategorized=bool(uncategorized_reseller_plans(plans))
        )
    else:
        text, rows = PICK_MODE, [[button] for button in _mode_buttons(plans, ui)]
    return format_message(TITLE, text), InlineKeyboardMarkup(inline_keyboard=[*rows, [kb.back_button(ui, "menu:home")]])


async def apply_category(session: AsyncSession, ui: dict, raw: str) -> Screen:
    """One category's plans; ``ValueError`` says why there are none to show."""
    plans = await list_active_reseller_plans(session)
    categories = await reseller_categories_for_menu(session, reseller_plans=plans)
    if raw == "none":
        category, own = None, uncategorized_reseller_plans(plans)
    else:
        category = next((item for item in categories if str(int(item.id)) == raw), None)
        if category is None:
            raise ValueError(feedback.CATEGORY_NOT_FOUND)
        if _lone_category(categories, plans) is category:
            return _lone_screen(category, plans, ui)
        own = reseller_plans_in_category(plans, int(category.id))
    if not own:
        raise ValueError(feedback.NO_PLANS_IN_CATEGORY)
    known = {int(category.id): category} if category is not None else None
    title = html.escape(kb._category_button_label(category)) if category is not None else OTHERS
    return (
        format_message(title, category_plans_body(category, own, prompt=feedback.PICK_PLAN_BELOW)),
        plan_list_keyboard(own, back_callback=HOME, ui=ui, categories=known),
    )
