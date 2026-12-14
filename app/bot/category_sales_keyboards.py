"""Bot buttons of what a plan category sells besides its fixed plans: custom plan and wholesale."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.bot.keyboards import _category_button_label, _ikb, _label_or, _t, custom_plan_color
from app.services.button_styles import resolve_category_button_style


def category_custom_button(ui: dict | None, category_id: int) -> InlineKeyboardButton:
    """«پلن دلخواه» inside a category: the category's terms, and the service joins it."""
    return _ikb(
        _label_or(ui, "btn_shop_kind_custom", "دلخواه"),
        callback_data=f"shop:catcustom:{int(category_id)}",
        ui=ui,
        label_key="btn_shop_kind_custom",
        **custom_plan_color(ui),
    )


def category_wholesale_button(ui: dict | None, category_id: int) -> InlineKeyboardButton:
    """«فروش عمده» inside a category: wholesale of that category's plans."""
    return _ikb(
        _t(ui, "btn_wholesale") or "📦 فروش عمده",
        callback_data=f"shop:wholesale:cat:{int(category_id)}",
        style_id="shop_kind_wholesale",
        style_fallback="primary",
        ui=ui,
        label_key="btn_wholesale",
    )


def wholesale_categories_keyboard(
    categories: list, ui: dict | None = None, *, include_other: bool = False
) -> InlineKeyboardMarkup:
    """Wholesale start with shop categories: one button per category, then «سایر», then Back."""
    rows = [
        [
            _ikb(
                _category_button_label(cat),
                callback_data=f"shop:wholesale:cat:{int(cat.id)}",
                style=resolve_category_button_style(ui, cat),
                icon_custom_emoji_id=getattr(cat, "icon_custom_emoji_id", None),
            )
        ]
        for cat in categories
    ]
    if include_other:
        rows.append(
            [_ikb("سایر", callback_data="shop:wholesale:cat:none", style_id="shop_kind_wholesale", style_fallback="primary", ui=ui)]
        )
    rows.append([_ikb(_t(ui, "btn_back"), callback_data="shop:list", style_id="back", ui=ui, label_key="btn_back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)
