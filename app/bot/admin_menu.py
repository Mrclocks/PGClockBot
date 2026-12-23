"""Keyboards of the owner's admin panel that are new with the nine-door home.

The home is open work first, then search beside the command center, «🛍 فروش دستی», then the doors in pairs and
«🖥 پاسارگارد» alone under them (settings holds the same button); «🎧 پشتیبانی» holds the tickets and the outage board.
«📊 گزارش‌ها» collects the reports, and «🎨 ظاهر و دکمه‌ها» gathers everything about how the
bot looks: button colors and texts and the main menu (the menu editor opens from the settings hub).
Every screen ends with one back row.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.bot.admin_menu_entries import (
    ADMIN_HOME_CALLBACK,
    BROADCAST_DOOR,
    DASHBOARD,
    MAIN_MENU_CALLBACK,
    REPORTS_DOOR,
    RESELLERS_DOOR,
    REWARDS_DOOR,
    SALES_DOOR,
    PASARGUARD_DOOR,
    SALES_REPORT,
    SETTINGS_DOOR,
    SUPPORT_DOOR,
    TICKETS,
    SupportExtras,
    USER_PREVIEW,
    USERS_DOOR,
)
from app.bot.deposit_entries import ADMIN_HAND_SALE
from app.bot.edit_mode import editable_screen
from app.bot.hub_entries import ADMIN_ASSISTANT, ADMIN_COMMAND_CENTER, ADMIN_SEARCH, ADMIN_STAFF_AUDIT, HubEntry
from app.bot.inbox_entries import ADMIN_INBOX
from app.bot.nav_inline import _hub_back_row, _hub_entry_button, _pack_hub_keyboard, _pairs, queue_shortcut_row
from app.bot.outage_board_entries import ADMIN_OUTAGE_BOARD
from app.bot.row_layout import arrange_buttons
from app.bot.settings_groups import back_from_section
from app.bot.shop_marketing_entries import ADMIN_FUNNEL
from app.services.admin_counters import PendingCounts
from app.services.assistant_settings import is_switched_on

BUTTON_TEXTS = HubEntry("btn_adm_st_labels", "adm:st:sec:labels", "🔤 متن دکمه‌ها")
BUTTON_COLORS = HubEntry("btn_adm_st_colors", "bcl:a:g", "🎨 رنگ دکمه‌ها")
# The other settings of «🎨 ظاهر و دکمه‌ها»: (sub id of the «menu» settings section, button text).
APPEARANCE_SUBS: tuple[tuple[str, str], ...] = (
    ("order", "🏠 منوی اصلی: نمایش و ترتیب"),
    ("layout", "▦ چیدمان کیبورد"),
    ("dates", "📅 نمایش تاریخ"),
    ("chat", "💬 صفحهٔ چت"),
    ("editor", "⚙️ روشن و خاموش کردن ویرایش منوها"),
)

HOME_DOORS: tuple[HubEntry, ...] = (
    USERS_DOOR,
    RESELLERS_DOOR,
    SALES_DOOR,
    REWARDS_DOOR,
    BROADCAST_DOOR,
    SUPPORT_DOOR,
    REPORTS_DOOR,
    SETTINGS_DOOR,
)


@editable_screen("a.home")
def admin_home_keyboard(ui: dict | None = None, *, queue: PendingCounts | None = None) -> InlineKeyboardMarkup:
    """Open work (only while there is some), search and the command center, selling by hand, then the doors."""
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
    badges = {SUPPORT_DOOR.callback: queue.tickets}
    doors = [_hub_entry_button(ui, door, badge=badges.get(door.callback, 0)) for door in HOME_DOORS]
    tools = [_hub_entry_button(ui, ADMIN_SEARCH), _hub_entry_button(ui, ADMIN_COMMAND_CENTER)]
    if is_switched_on(ui):
        rows.append([_hub_entry_button(ui, ADMIN_ASSISTANT)])
    rows.extend(arrange_buttons([tools, [_hub_entry_button(ui, ADMIN_HAND_SALE)], *_pairs(doors), [_hub_entry_button(ui, PASARGUARD_DOOR)]], ui))
    rows.append(_hub_back_row(ui, callback_data=MAIN_MENU_CALLBACK))
    return InlineKeyboardMarkup(inline_keyboard=rows)


@editable_screen("a.reports")
def admin_reports_hub_keyboard(ui: dict | None = None) -> InlineKeyboardMarkup:
    """The dashboard, the financial report, customer behaviour and the staff record."""
    buttons = [
        _hub_entry_button(ui, entry)
        for entry in (ADMIN_INBOX, DASHBOARD, SALES_REPORT, ADMIN_FUNNEL, ADMIN_STAFF_AUDIT)
    ]
    return _pack_hub_keyboard(buttons, ui, back_callback=ADMIN_HOME_CALLBACK)


@editable_screen("a.support")
def admin_support_hub_keyboard(
    ui: dict | None = None, *, pending_tickets: int = 0, extras: SupportExtras | None = None
) -> InlineKeyboardMarkup:
    """Customer tickets, then the outage board while customers may report outages or an incident is open."""
    extras = extras or SupportExtras()
    buttons = [_hub_entry_button(ui, TICKETS, badge=pending_tickets)]
    if extras.show_outages or extras.open_outages > 0:
        buttons.append(_hub_entry_button(ui, ADMIN_OUTAGE_BOARD, badge=extras.open_outages))
    return _pack_hub_keyboard(buttons, ui, back_callback=ADMIN_HOME_CALLBACK)


@editable_screen("a.look")
def admin_appearance_keyboard(ui: dict | None = None) -> InlineKeyboardMarkup:
    """Colors and texts of the buttons, then the main menu and keyboard settings as lists.

    The menu editor itself opens from the settings hub, one step up, so it is not repeated here.
    """
    subs = [
        InlineKeyboardButton(text=text, callback_data=f"adm:st:sub:menu:{sub_id}") for sub_id, text in APPEARANCE_SUBS
    ]
    rows = arrange_buttons(
        [
            [_hub_entry_button(ui, BUTTON_COLORS), _hub_entry_button(ui, BUTTON_TEXTS)],
            *_pairs(subs),
            [_hub_entry_button(ui, USER_PREVIEW)],
        ],
        ui,
    )
    rows.append(_hub_back_row(ui, callback_data=back_from_section("menu")))
    return InlineKeyboardMarkup(inline_keyboard=rows)
