"""The list page of a settings area and its desktop menu (DESIGN_SYSTEM.md §6-2).

A settings area opens on a list: one titled card per group and one row per settings page, each with an icon
and a one-line description. On a wide screen the same rows are a menu beside every page of the area. The rows
come from the same grouped tabs the role already holds (``settings_tab_groups.group_settings_tabs``), so neither
shows a page the role may not open.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from app.services.settings_tab_groups import SettingsTab, SettingsTabGroup
from app.services.users import PANEL_SETTINGS_TABS

# ``/settings?tab=system`` is the list of the system settings area; the pages keep their own keys.
SYSTEM_LIST_TAB = "system"
SECURITY_TAB = SettingsTab("security", "امنیت", "/security")
PROXY_TAB = SettingsTab("proxy", "پروکسی خروجی", "/settings/proxy")
UPDATE_TAB = SettingsTab("update", "آپدیت", "/settings?tab=update")
ASSISTANT_TAB = SettingsTab("assistant", "دستیار هوشمند", "/settings/assistant")
# Pages of the owner that stand on the «تنظیمات» list itself, not inside the system settings.
OWN_TABS = (UPDATE_TAB, ASSISTANT_TAB)

# One line per settings page: what you change there, in the words of its own fields.
TAB_DESCRIPTIONS: dict[str, str] = {
    "identity": "خوش‌آمد، نام و عکس ربات",
    "welcome": "پیام خوش‌آمد و نام فروشگاه",
    "appearance": "نام، توضیح و عکس ربات در تلگرام",
    "brand": "رنگ و لوگوی فروشگاه",
    "menu": "چیدمان و ترتیب دکمه‌های منوی اصلی",
    "miniapp": "ظاهر و فعال بودن مینی‌اپ",
    "links": "لینک آمادهٔ هر بخش ربات برای مشتری",
    "messages": "متن پیام‌هایی که ربات می‌فرستد",
    "buttons": "متن و رنگ دکمه‌های ربات",
    "colors": "رنگ دکمه‌های ربات",
    "screens": "تیتر و توضیح بالای هر منو",
    "variables": "متغیرهایی که در متن پیام‌ها به کار می‌روند",
    "delivery": "نام سرویس، QR اشتراک و آموزش اتصال",
    "naming": "قالب نام سرویس‌های ساخته‌شده",
    "qr": "QR لینک اشتراک",
    "guides": "آموزش اتصال برای هر سیستم‌عامل",
    "limits": "قوانین خرید و محدودیت‌های فروش",
    "faq": "سوال و جواب آماده زیر «پشتیبانی»",
    "service_import": "افزودن سرویس‌های قبلی کاربران",
    "service_actions": "تمدید خودکار، توقف، انتقال، رزرو و لغو",
    "customer_services": "افزودن، توقف، انتقال و لغو سرویس",
    "notifications": "خبرهایی که در تلگرام می‌گیرید",
    "customer_alerts": "خبر حجم، زمان و تمدید به مشتری",
    "daily_report": "گزارش روزانهٔ فروش",
    "bot": "توکن و اتصال ربات اختصاصی فروشگاه",
}

# Icons from _icons.html; a tab without its own falls back to the icon of its area.
TAB_ICONS: dict[str, str] = {
    "identity": "bot",
    "welcome": "bot",
    "appearance": "bot",
    "brand": "palette",
    "menu": "menu",
    "miniapp": "phone",
    "links": "external",
    "messages": "message",
    "buttons": "plans",
    "colors": "palette",
    "screens": "template",
    "variables": "custom",
    "delivery": "cart",
    "naming": "template",
    "qr": "qr",
    "guides": "help",
    "limits": "shield",
    "faq": "chat",
    "service_import": "download",
    "service_actions": "time",
    "customer_services": "download",
    "notifications": "inbox",
    "customer_alerts": "expiring",
    "daily_report": "sales",
    "bot": "bot",
}


SYSTEM_DESCRIPTIONS: dict[str, str] = {
    "general": "پورت و نشانی وب‌پنل و تنظیمات پایه",
    "backup": "ساخت، برگرداندن و انتقال سرور",
    "pwa": "نوار موبایل، نام و رنگ برند وب‌پنل",
    "ssl": "دامنه و گواهی پنل و مینی‌اپ",
    "bot": "توکن ربات و اتصال پاسارگارد",
    "update": "نسخهٔ نصب‌شده و به‌روزرسانی پنل",
    "security": "هویت ادمین وب و تلگرام، نام کاربری و رمز",
    "proxy": "تلگرام، پاسارگارد و درگاه‌ها",
    "assistant": "مدل هوش مصنوعی و مصرف ماه",
}
SYSTEM_ICONS: dict[str, str] = {
    "general": "gear",
    "backup": "download",
    "pwa": "palette",
    "ssl": "globe",
    "bot": "connection",
    "update": "refresh",
    "security": "shield",
    "proxy": "nodes",
    "assistant": "spark",
}


@dataclass(frozen=True, slots=True)
class HubRow:
    label: str
    href: str
    description: str
    icon: str
    # A short state at the end of the row («۳ روشن»); empty shows none.
    value: str = ""
    # The state is news worth opening the page for, so its word has the brand's colour.
    is_new: bool = False


@dataclass(frozen=True, slots=True)
class HubSection:
    label: str
    rows: tuple[HubRow, ...]


@dataclass(frozen=True, slots=True)
class SettingsPlace:
    """Where a settings page sits: its group and its own entry in the list."""

    group: SettingsTabGroup
    tab: SettingsTab


def tab_href(tab: SettingsTab, base: str) -> str:
    return tab.href or f"{base}?tab={tab.key}"


def hub_sections(
    groups: tuple[SettingsTabGroup, ...],
    base: str,
    *,
    area_icon: str,
    descriptions: dict[str, str] | None = None,
    icons: dict[str, str] | None = None,
) -> tuple[HubSection, ...]:
    """One section per group, one row per tab, in the order the groups already have."""
    descriptions = TAB_DESCRIPTIONS if descriptions is None else descriptions
    icons = TAB_ICONS if icons is None else icons
    return tuple(
        HubSection(
            label=group.label,
            rows=tuple(
                HubRow(
                    label=tab.label,
                    href=tab_href(tab, base),
                    description=descriptions.get(tab.key, ""),
                    icon=icons.get(tab.key, area_icon),
                )
                for tab in group.tabs
            ),
        )
        for group in groups
    )


def settings_place(groups: tuple[SettingsTabGroup, ...], active: str) -> SettingsPlace | None:
    """The group and list entry of ``active`` (a tab key or a section of a merged tab), if any."""
    for group in groups:
        for tab in group.tabs:
            if tab.shows(active):
                return SettingsPlace(group=group, tab=tab)
    return None


def system_settings_groups(active: str = "") -> tuple[SettingsTabGroup, ...]:
    """The system settings area as one untitled group: the web panel's own pages and security, without ``OWN_TABS``."""
    pages = (SettingsTab(key, label) for key, label in PANEL_SETTINGS_TABS if key != UPDATE_TAB.key)
    tabs = (*pages, PROXY_TAB, SECURITY_TAB)
    return (SettingsTabGroup(key="system", label="", tabs=tabs, is_active=any(tab.shows(active) for tab in tabs)),)


def own_row(tab: SettingsTab) -> HubRow:
    """The row of one of ``OWN_TABS`` on the «تنظیمات» list."""
    return HubRow(tab.label, tab.href, SYSTEM_DESCRIPTIONS[tab.key], SYSTEM_ICONS[tab.key])


def with_version(sections: tuple[HubSection, ...], version: str, *, is_new: bool) -> tuple[HubSection, ...]:
    """The same list with the installed version beside «آپدیت», or the word that a newer one is out."""
    def dressed(row: HubRow) -> HubRow:
        if row.href != UPDATE_TAB.href:
            return row
        return replace(row, value="نسخهٔ تازه" if is_new else version, is_new=is_new)

    return tuple(replace(section, rows=tuple(dressed(row) for row in section.rows)) for section in sections)


def system_hub_sections() -> tuple[HubSection, ...]:
    return hub_sections(
        system_settings_groups(), "/settings", area_icon="gear", descriptions=SYSTEM_DESCRIPTIONS, icons=SYSTEM_ICONS
    )
