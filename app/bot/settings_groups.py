"""The owner's settings menu: five subjects, named like the web panel's settings areas.

Four of them open a screen with their sections; «اعلان‌ها» is one section, so its button opens it directly.
A section about one menu only opens from that menu instead (``SECTION_MENUS``, ``SUB_MENUS``). This module imports no keyboard code, so the hub, the group screens and the section handlers can share it.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.bot.admin_menu_entries import (
    APPEARANCE_CALLBACK,
    BACKUP,
    RESELLERS_HUB_CALLBACK,
    REWARDS_HUB_CALLBACK,
    SETTINGS_HUB_CALLBACK,
)
from app.bot.hub_entries import ADMIN_QUICK_LINKS, SERVICE_SHOP_REVIEW, HubEntry
from app.bot.service_cleanup_entries import ADMIN_SERVICE_CLEANUP
from app.bot.upkeep_entries import ADMIN_ORDER_PURGE, ADMIN_SERVER_TOOLS

PAYMENT_SECTION = "pay"
NOTIFY_SECTION = "notify"


def section_callback(sec_id: str) -> str:
    return APPEARANCE_CALLBACK if sec_id == "menu" else f"adm:st:sec:{sec_id}"


@dataclass(frozen=True, slots=True)
class SettingsGroup:
    """One group screen: ``sections`` are settings sections, ``doors`` other screens beside them."""

    key: str
    label_key: str
    label: str
    sections: tuple[str, ...]
    doors: tuple[HubEntry, ...] = ()

    @property
    def callback(self) -> str:
        return f"adm:st:grp:{self.key}"

    @property
    def screen_id(self) -> str:
        return f"a.settings.{self.key}"


GROUPS: tuple[SettingsGroup, ...] = (
    SettingsGroup("bot", "btn_adm_stg_bot", "🎨 ظاهر و متن‌ها", ("shop", "menu", "texts")),
    SettingsGroup("sale", "btn_adm_stg_sale", "💳 فروش و پرداخت", (PAYMENT_SECTION, "buy", "trial")),
    SettingsGroup(
        "customer",
        "btn_adm_stg_customer",
        "👥 مشتری و سرویس",
        ("access", "limits", "support"),
        (ADMIN_QUICK_LINKS,),
    ),
    SettingsGroup(
        "system",
        "btn_adm_stg_system",
        "🖥 سیستم و نگهداری",
        (),
        (BACKUP, ADMIN_SERVICE_CLEANUP, ADMIN_ORDER_PURGE, SERVICE_SHOP_REVIEW, ADMIN_SERVER_TOOLS),
    ),
)
ALERTS = HubEntry("btn_adm_st_notify", section_callback(NOTIFY_SECTION), "🔔 اعلان‌ها")

# Sections and single subsections that open from the menu they belong to, not from the settings.
SECTION_MENUS: dict[str, str] = {"resellers": RESELLERS_HUB_CALLBACK, "loyalty": REWARDS_HUB_CALLBACK}
SUB_MENUS: dict[tuple[str, str], str] = {
    ("loyalty", "wheel"): "nv:adm:loy:settings",
    ("loyalty", "invite"): REWARDS_HUB_CALLBACK,
}

_GROUP_OF_SECTION = {sec_id: group for group in GROUPS for sec_id in group.sections}
_GROUP_OF_DOOR = {door.callback: group for group in GROUPS for door in group.doors}


def back_from_section(sec_id: str) -> str:
    """The group or menu a section is listed in; a section outside both goes back to the settings menu."""
    group = _GROUP_OF_SECTION.get(sec_id)
    return group.callback if group else SECTION_MENUS.get(sec_id, SETTINGS_HUB_CALLBACK)


def back_from_door(callback: str) -> str:
    group = _GROUP_OF_DOOR.get(callback)
    return group.callback if group else SETTINGS_HUB_CALLBACK
