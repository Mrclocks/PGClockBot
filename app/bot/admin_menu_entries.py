"""Buttons of the owner's admin panel: the home doors and the leaves that moved between screens.

Each entry keeps the label key it had before the panel was regrouped, so a label or colour the
owner already changed stays on the button that does the same job. Screens import these entries;
this module imports no keyboard code, so any screen can use them without an import cycle.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.bot.backup_entry import BACKUP_PANEL_CALLBACK, BACKUP_SETTINGS_CALLBACK
from app.bot.backup_entry import LABEL_KEY as BACKUP_SETTINGS_LABEL_KEY
from app.bot.hub_entries import HubEntry

ADMIN_HOME_CALLBACK = "nv:adm:home"
USERS_HUB_CALLBACK = "nv:adm:users"
RESELLERS_HUB_CALLBACK = "nv:adm:resellers"
SALES_HUB_CALLBACK = "nv:adm:plans"
REWARDS_HUB_CALLBACK = "nv:adm:marketing"
BROADCAST_HUB_CALLBACK = "nv:adm:broadcast"
# «✍️ پیام جدید»: the audience of a new group message is its first step.
NEW_BROADCAST_CALLBACK = "nv:adm:bc:new"
REPORTS_HUB_CALLBACK = "nv:adm:reports"
PASARGUARD_HUB_CALLBACK = "nv:adm:pg"
# «🎧 پشتیبانی»: customer tickets and, while it matters, the outage board.
SUPPORT_HUB_CALLBACK = "nv:adm:support"
SETTINGS_HUB_CALLBACK = "nv:adm:settings"
BACKUP_HUB_CALLBACK = BACKUP_PANEL_CALLBACK
# «🎨 ظاهر و دکمه‌ها»: the menu editor, button colors and texts, and the «menu» section's settings.
APPEARANCE_CALLBACK = "adm:st:look"
# Screens that only listed other settings screens; buttons on older messages open the section now.
LEGACY_GROUP_SECTIONS: dict[str, str] = {"adm:st:grp:buy": "buy", "adm:st:grp:help": "support"}
# Settings-hub buttons that open a group screen instead of the section their label key is named after.
SETTINGS_GROUP_BY_SECTION: dict[str, str] = {"menu": APPEARANCE_CALLBACK}
MAIN_MENU_CALLBACK = "menu:home"

USERS_DOOR = HubEntry("btn_adm_users", USERS_HUB_CALLBACK, "👥 کاربران")
RESELLERS_DOOR = HubEntry("btn_adm_resellers", RESELLERS_HUB_CALLBACK, "🤝 نمایندگان")
SALES_DOOR = HubEntry("btn_adm_plans", SALES_HUB_CALLBACK, "📦 فروش و پلن‌ها")
REWARDS_DOOR = HubEntry("btn_adm_hub_marketing", REWARDS_HUB_CALLBACK, "🎁 تخفیف و جوایز")
BROADCAST_DOOR = HubEntry("btn_adm_broadcast", BROADCAST_HUB_CALLBACK, "📢 پیام گروهی")
NEW_BROADCAST = HubEntry("btn_adm_bc_new", NEW_BROADCAST_CALLBACK, "✍️ پیام جدید")
REPORTS_DOOR = HubEntry("btn_adm_hub_reports", REPORTS_HUB_CALLBACK, "📊 گزارش‌ها")
PASARGUARD_DOOR = HubEntry("btn_adm_hub_server", PASARGUARD_HUB_CALLBACK, "🖥 پاسارگارد")
SUPPORT_DOOR = HubEntry("btn_adm_hub_support", SUPPORT_HUB_CALLBACK, "🎧 پشتیبانی")
SETTINGS_DOOR = HubEntry("btn_adm_settings", SETTINGS_HUB_CALLBACK, "⚙️ تنظیمات")

# Leaves of the former daily-operations hub, now on the screen of their subject.
DASHBOARD = HubEntry("btn_adm_dash", "adm:dash", "📊 داشبورد")
SALES_REPORT = HubEntry("btn_adm_reports", "adm:reports:week", "📈 گزارش مالی")
ORDERS = HubEntry("btn_adm_orders", "adm:orders", "🛒 سفارش‌ها")
RECEIPTS = HubEntry("btn_adm_payments", "adm:payments", "🧾 رسیدها")
TICKETS = HubEntry("btn_adm_tickets", "adm:tickets", "🎫 تیکت‌ها")
CONNECTION_STATUS = HubEntry("btn_connection_status_admin", "cma:home:0", "📡 وضعیت اتصال")

# Settings that belong to one menu open from it (``settings_groups.SECTION_MENUS`` and ``SUB_MENUS``).
RESELLER_SETTINGS = HubEntry("btn_adm_st_resellers", "adm:st:sec:resellers", "⚙️ تنظیمات نمایندگان")
INVITE_SETTINGS = HubEntry("btn_adm_invite_settings", "adm:st:sub:loyalty:invite", "🤝 پاداش و متن دعوت")

# Leaves of the former system hub, now under settings.
BACKUP = HubEntry("btn_adm_st_backup", BACKUP_HUB_CALLBACK, "💾 بکاپ")
BACKUP_SETTINGS = HubEntry(BACKUP_SETTINGS_LABEL_KEY, BACKUP_SETTINGS_CALLBACK, "⚙️ تنظیمات بکاپ")
EDIT_MODE = HubEntry("btn_adm_edit_mode", "ed:a:h", "✏️ حالت ویرایش منوها")
USER_PREVIEW = HubEntry("btn_adm_preview", "nv:adm:preview", "👁 پیش‌نمایش منوی کاربر")


@dataclass(frozen=True, slots=True)
class SupportExtras:
    """What the owner's «🎧 پشتیبانی» shows beside the tickets: the outage board while it matters."""

    show_outages: bool = False
    open_outages: int = 0
