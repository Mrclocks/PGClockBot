"""Keyboards of the owner's admin panel that are new with the eight-door home.

The home is open work first, then search, then eight doors in pairs. «📊 گزارش‌ها» collects the
reports, and three settings screens group sections that belong together: «🎨 ظاهر منوها»,
«🛒 خرید و تحویل» and «🎧 پشتیبانی و آموزش». Every screen ends with one back row.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.bot.admin_menu_entries import (
    ADMIN_HOME_CALLBACK,
    BROADCAST_DOOR,
    DASHBOARD,
    EDIT_MODE,
    MAIN_MENU_CALLBACK,
    REPORTS_DOOR,
    RESELLERS_DOOR,
    REWARDS_DOOR,
    SALES_DOOR,
    SALES_REPORT,
    SERVER_DOOR,
    SETTINGS_DOOR,
    SETTINGS_HUB_CALLBACK,
    USER_PREVIEW,
    USERS_DOOR,
)
from app.bot.hub_entries import ADMIN_SEARCH, ADMIN_STAFF_AUDIT, HubEntry
from app.bot.nav_inline import _hub_back_row, _hub_entry_button, _pack_hub_keyboard, _pairs, queue_shortcut_row
from app.bot.row_layout import arrange_buttons
from app.bot.edit_mode import editable_screen
from app.bot.shop_marketing_entries import FUNNEL_CALLBACK
from app.services.admin_counters import PendingCounts

USER_BEHAVIOR = HubEntry("btn_adm_funnel", FUNNEL_CALLBACK, "🧭 رفتار کاربران")
MENU_LAYOUT = HubEntry("btn_adm_st_layout", "adm:st:sec:menu", "🧩 چیدمان، رنگ و تاریخ")
BUTTON_TEXTS = HubEntry("btn_adm_st_labels", "adm:st:sec:labels", "🔤 متن دکمه‌ها")
BUY_RULES = HubEntry("btn_adm_st_rules", "adm:st:sec:buy", "🧾 قوانین خرید")
DELIVERY = HubEntry("btn_adm_st_access", "adm:st:sec:access", "📦 تحویل سرویس")
TRIAL_AND_NAMING = HubEntry("btn_adm_st_trial", "adm:st:sec:service", "🧪 تست و نام‌گذاری")
SUPPORTERS = HubEntry("btn_adm_st_supporters", "adm:st:sec:support", "🎧 پشتیبان‌ها")
GUIDES = HubEntry("btn_adm_st_guides", "adm:st:sec:guides", "📚 آموزش اتصال")

HOME_DOORS: tuple[HubEntry, ...] = (
    USERS_DOOR,
    RESELLERS_DOOR,
    SALES_DOOR,
    REWARDS_DOOR,
    BROADCAST_DOOR,
    REPORTS_DOOR,
    SERVER_DOOR,
    SETTINGS_DOOR,
)


@editable_screen("a.home")
def admin_home_keyboard(ui: dict | None = None, *, queue: PendingCounts | None = None) -> InlineKeyboardMarkup:
    """Open work (only while there is some), search across the panel, then the eight doors."""
    queue = queue or PendingCounts()
    rows: list[list[InlineKeyboardButton]] = []
    shortcuts = queue_shortcut_row(
        ui,
        payments=queue.payments,
        tickets=queue.tickets,
        cancellations=queue.cancellations,
        deliveries=queue.deliveries,
    )
    if shortcuts:
        rows.append(shortcuts)
    doors = [_hub_entry_button(ui, door) for door in HOME_DOORS]
    rows.extend(arrange_buttons([[_hub_entry_button(ui, ADMIN_SEARCH)], *_pairs(doors)], ui))
    rows.append(_hub_back_row(ui, callback_data=MAIN_MENU_CALLBACK))
    return InlineKeyboardMarkup(inline_keyboard=rows)


@editable_screen("a.reports")
def admin_reports_hub_keyboard(ui: dict | None = None) -> InlineKeyboardMarkup:
    """The dashboard, sales and revenue, customer behaviour and the staff record."""
    buttons = [_hub_entry_button(ui, entry) for entry in (DASHBOARD, SALES_REPORT, USER_BEHAVIOR, ADMIN_STAFF_AUDIT)]
    return _pack_hub_keyboard(buttons, ui, back_callback=ADMIN_HOME_CALLBACK)


@editable_screen("a.look")
def admin_appearance_keyboard(ui: dict | None = None) -> InlineKeyboardMarkup:
    """Edit mode changes any menu on the menu itself; the rest are the classic settings forms."""
    rows = arrange_buttons(
        [
            [_hub_entry_button(ui, EDIT_MODE)],
            [_hub_entry_button(ui, USER_PREVIEW)],
            [_hub_entry_button(ui, MENU_LAYOUT), _hub_entry_button(ui, BUTTON_TEXTS)],
        ],
        ui,
    )
    rows.append(_hub_back_row(ui, callback_data=SETTINGS_HUB_CALLBACK))
    return InlineKeyboardMarkup(inline_keyboard=rows)


@editable_screen("a.buy")
def admin_buy_settings_keyboard(ui: dict | None = None) -> InlineKeyboardMarkup:
    """Purchase rules, how a bought service is delivered, and the trial and service names."""
    buttons = [_hub_entry_button(ui, entry) for entry in (BUY_RULES, DELIVERY, TRIAL_AND_NAMING)]
    return _pack_hub_keyboard(buttons, ui, back_callback=SETTINGS_HUB_CALLBACK)


@editable_screen("a.help")
def admin_help_settings_keyboard(ui: dict | None = None) -> InlineKeyboardMarkup:
    """Support contacts and tickets, and the connection guides customers read."""
    buttons = [_hub_entry_button(ui, entry) for entry in (SUPPORTERS, GUIDES)]
    return _pack_hub_keyboard(buttons, ui, back_callback=SETTINGS_HUB_CALLBACK)
