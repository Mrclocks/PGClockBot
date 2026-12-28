"""Web panel search: customers, pages, settings tabs and single settings, limited to what the viewer may open.

Built from the sidebar registry and the settings catalogue, so a result never leads to a page the
viewer cannot open. Matching reuses the Telegram settings search (Persian folding, one-typo tolerance).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser
from app.services.panel_nav import RETRIAL_HREF, TOOLS_KEY, TRIAL_USERS_HREF, NavViewer, build_sidebar
from app.services.representative_settings import SECTIONS
from app.services.resellers import RESELLER_SETTINGS_TABS
from app.services.settings_hub import ASSISTANT_TAB, SECURITY_HREF, SECURITY_LABEL, SYSTEM_ICONS, TAB_ICONS, UPDATE_TAB
from app.services.settings_search import SettingsSearchEntry, search_settings
from app.services.settings_tab_groups import BOT_AREA, CUSTOMER_AREA, CUSTOMER_AREA_TITLE, group_settings_tabs
from app.services.user_search import search_bot_users
from app.services.settings_button_labels import SHOP_ONLY_GROUP
from app.services.users import (
    PANEL_SETTINGS_TABS,
    PLATFORM_ONLY_SETTING_GROUPS,
    SETTING_GROUPS,
    SETTINGS_DOMAIN_REDIRECTS,
    SETTINGS_TABS,
    TAB_SETTING_GROUPS,
)
from app.services.users_ops import scoped_users_where, users_list_href

PANEL_SEARCH_LIMIT = 12
CUSTOMER_HITS = 4
CUSTOMERS_PATH = "/users"
OWNER_SETTINGS_BASE = "/settings"
SHOP_SETTINGS_BASE = "/shop-settings"
SYSTEM_SETTINGS_LABEL = "تنظیمات سیستم"
SETTINGS_LABEL = "تنظیمات"
REPRESENTATIVE_SETTINGS_LABEL = "تنظیمات نمایندگی"
# Settings kept beside the page they belong to, at the address they redirect to.
AREA_SETTINGS_LABELS: dict[str, str] = {
    "payment": "تنظیمات مالی",
    "supports": "تنظیمات پشتیبانی",
    "loyalty": "تنظیمات دعوت دوستان",
}
AREA_SETTINGS_ICONS: dict[str, str] = {"payment": "card", "supports": "ticket", "loyalty": "loyalty"}
PAGES_GROUP = "صفحه‌ها"
RETRIAL_PERMISSION = "trial_reset"
SETTINGS_GROUP = "تنظیم‌ها"
CUSTOMERS_GROUP = "مشتری‌ها"


@dataclass(frozen=True, slots=True)
class PanelSearchHit:
    label: str
    where: str
    href: str
    icon: str
    group: str


@dataclass(frozen=True, slots=True)
class PanelSearchGroup:
    label: str
    hits: tuple[PanelSearchHit, ...]


def _entry(label: str, where: str, href: str, icon: str = "", group: str = SETTINGS_GROUP) -> SettingsSearchEntry:
    # section_id carries the link; section_title is the place shown under the label; key and sub_id carry the icon
    # and the group of the result.
    return SettingsSearchEntry(label=label, section_id=href, section_title=where, sub_id=group, sub_title="", key=icon)


def _field_labels(tab_key: str, *, for_shop: bool = False) -> list[str]:
    hidden = PLATFORM_ONLY_SETTING_GROUPS if for_shop else frozenset({SHOP_ONLY_GROUP})
    return [
        str(field[1])
        for group_name in TAB_SETTING_GROUPS.get(tab_key, [])
        if group_name not in hidden
        for field in SETTING_GROUPS.get(group_name, [])
    ]


def _tab_entries(
    tab_key: str, tab_label: str, href: str, *, tab_where: str, area: str, icon: str, for_shop: bool = False
) -> list[SettingsSearchEntry]:
    """The tab itself plus every setting field on it, all linking to the tab under the tab's own icon."""
    entries = [_entry(tab_label, tab_where, href, icon)]
    entries.extend(
        _entry(label, f"{area} › {tab_label}", href, icon) for label in _field_labels(tab_key, for_shop=for_shop)
    )
    return entries


def _settings_tab_entries(
    base: str, tabs: Sequence[tuple[str, str]], area_key: str, area: str, *, for_shop: bool = False
) -> list[SettingsSearchEntry]:
    entries: list[SettingsSearchEntry] = []
    for group in group_settings_tabs(tabs, "", area=area_key):
        for tab in group.tabs:
            icon = TAB_ICONS.get(tab.key, "gear")
            if tab.sections:
                entries.append(_entry(tab.label, f"{area} › {group.label}", tab.href or f"{base}?tab={tab.key}", icon))
            for section in tab.sections or (tab,):
                href = section.href or f"{base}?tab={section.key}"
                where = f"{area} › {tab.label}" if tab.sections else f"{area} › {group.label}"
                entries.extend(
                    _tab_entries(
                        section.key, section.label, href, tab_where=where, area=area, for_shop=for_shop,
                        icon=TAB_ICONS.get(section.key, icon),
                    )
                )
    return entries


def _system_entries() -> list[SettingsSearchEntry]:
    entries: list[SettingsSearchEntry] = []
    for key, label in PANEL_SETTINGS_TABS:
        href = f"{OWNER_SETTINGS_BASE}?tab={key}"
        where = SETTINGS_LABEL if key == UPDATE_TAB.key else SYSTEM_SETTINGS_LABEL
        entries.extend(_tab_entries(
            key, label, href, tab_where=where, area=where,
            icon=SYSTEM_ICONS.get(key, "gear"),
        ))
    entries.extend(_tab_entries(
        ASSISTANT_TAB.key, ASSISTANT_TAB.label, ASSISTANT_TAB.href, tab_where=SETTINGS_LABEL, area=SETTINGS_LABEL,
        icon=SYSTEM_ICONS[ASSISTANT_TAB.key],
    ))
    entries.append(_entry(SECURITY_LABEL, SETTINGS_LABEL, SECURITY_HREF, "shield"))
    return entries


def _area_settings_entries(page_labels: dict[str, str]) -> list[SettingsSearchEntry]:
    """Settings of one area, only when the page they belong to is in the viewer's sidebar."""
    entries: list[SettingsSearchEntry] = []
    for key, label in AREA_SETTINGS_LABELS.items():
        href = SETTINGS_DOMAIN_REDIRECTS[key]
        page = page_labels.get(urlsplit(href).path)
        if page:
            entries.extend(_tab_entries(key, label, href, tab_where=page, area=page, icon=AREA_SETTINGS_ICONS[key]))
    return entries


def _representative_entries() -> list[SettingsSearchEntry]:
    """The sections of «تنظیمات نمایندگی», which only the Owner opens."""
    entries: list[SettingsSearchEntry] = []
    for section in SECTIONS:
        entries.extend(_tab_entries(
            section.tab, section.label, section.href, tab_where=REPRESENTATIVE_SETTINGS_LABEL,
            area=REPRESENTATIVE_SETTINGS_LABEL, icon=section.icon,
        ))
    return entries


def search_entries(viewer: NavViewer) -> list[SettingsSearchEntry]:
    """Searchable places for ``viewer``; settings appear only where its sidebar shows the settings page."""
    items = [(section.label, item) for section in build_sidebar(viewer, path="/") for item in section.items]
    entries = [_entry(item.label, where, item.href, item.icon, PAGES_GROUP) for where, item in items]
    # The settings of an area (payment, support, referral) come before the long text and colour tabs.
    entries += _area_settings_entries({urlsplit(item.href).path: item.label for _, item in items})
    keys = {item.key for _, item in items}
    # Each tool under the name of its area, as it sits in the area's list.
    entries += [
        _entry(label, item.label, href, item.icon, PAGES_GROUP)
        for _, item in items if item.key == TOOLS_KEY for label, href in viewer.tool_links
    ]
    if TRIAL_USERS_HREF in viewer.marketing_hrefs and (viewer.is_owner or RETRIAL_PERMISSION in viewer.perms):
        entries.append(_entry("ریست کاربران تست", "کاربران تست", RETRIAL_HREF, "trial", PAGES_GROUP))
    if "bot_settings" in keys:
        entries += _settings_tab_entries(OWNER_SETTINGS_BASE, SETTINGS_TABS, BOT_AREA, "تنظیمات ربات")
        entries += _settings_tab_entries(OWNER_SETTINGS_BASE, SETTINGS_TABS, CUSTOMER_AREA, CUSTOMER_AREA_TITLE)
    if "shop_settings" in keys:
        entries += _settings_tab_entries(
            SHOP_SETTINGS_BASE, RESELLER_SETTINGS_TABS, BOT_AREA, "تنظیمات فروشگاه", for_shop=True
        )
        entries += _settings_tab_entries(
            SHOP_SETTINGS_BASE, RESELLER_SETTINGS_TABS, CUSTOMER_AREA, CUSTOMER_AREA_TITLE, for_shop=True
        )
    if "system_settings" in keys:
        entries += _representative_entries()
        entries += _system_entries()
    return entries


def panel_search(viewer: NavViewer, query: str, *, limit: int = PANEL_SEARCH_LIMIT) -> list[PanelSearchHit]:
    """Best matches for ``query`` without duplicates (same label and link)."""
    seen: set[tuple[str, str]] = set()
    hits: list[PanelSearchHit] = []
    for entry in search_settings(search_entries(viewer), query, limit=limit * 3):
        key = (entry.label, entry.section_id)
        if key in seen:
            continue
        seen.add(key)
        hits.append(PanelSearchHit(entry.label, entry.section_title, entry.section_id, entry.key, entry.sub_id))
        if len(hits) >= limit:
            break
    return hits


def grouped_hits(hits: Iterable[PanelSearchHit]) -> tuple[PanelSearchGroup, ...]:
    """The hits by kind; the kind of the best match stands first and the order inside a kind stays."""
    by_group: dict[str, list[PanelSearchHit]] = {}
    for hit in hits:
        by_group.setdefault(hit.group, []).append(hit)
    return tuple(PanelSearchGroup(label, tuple(rows)) for label, rows in by_group.items())


def can_search_customers(viewer: NavViewer) -> bool:
    """Customers are found by whoever has the customers list in the menu."""
    return any(item.href == CUSTOMERS_PATH for section in build_sidebar(viewer, path="/") for item in section.items)


def _customer_hit(user: BotUser) -> PanelSearchHit:
    handle = f"@{user.username}" if user.username else str(user.telegram_id or "")
    return PanelSearchHit(
        label=(user.full_name or "").strip() or handle or f"#{user.id}",
        where=handle,
        href=users_list_href(uid=int(user.id)),
        icon="user",
        group=CUSTOMERS_GROUP,
    )


async def customer_hits(session: AsyncSession, query: str, *, shop_id: int | None) -> list[PanelSearchHit]:
    """The newest customers of one shop (``None`` = the platform) whose name, @username or id matches."""
    users, _ = await search_bot_users(session, query, scope=scoped_users_where(shop_id), limit=CUSTOMER_HITS)
    return [_customer_hit(user) for user in users]
