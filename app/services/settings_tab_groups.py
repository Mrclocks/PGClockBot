"""Group the flat bot-settings tab list into two settings areas, each with a few labelled sections.

The bot settings page (platform owner and shop owner variants) lists many tabs. They are split into the
«تنظیمات ربات» area and the «مشتری و سرویس» area, each with its own list, menu and sidebar entry. Grouping
only changes how the existing tab keys are presented; the keys, the ``?tab=`` URLs and the set of tabs each
role receives are untouched. A tab that no group claims falls into a trailing group of the bot area so it
can never disappear.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.services.authz import authz_from_staff, can_shop
from app.services.users import CUSTOMER_ALERTS_TAB

FALLBACK_GROUP_KEY = "more"
FALLBACK_GROUP_LABEL = "سایر"

MESSAGE_VARIABLES_TAB_KEY = "variables"
MESSAGE_VARIABLES_TAB = (MESSAGE_VARIABLES_TAB_KEY, "متغیرهای پیام")
MESSAGE_VARIABLES_PERMISSION = "shop_settings"
FAQ_TAB_KEY = "faq"
FAQ_TAB = (FAQ_TAB_KEY, "سوالات متداول")
FAQ_PAGE = "/faq"
OUTAGE_TAB_KEY = "outage"
OUTAGE_TAB = (OUTAGE_TAB_KEY, "گزارش قطعی")
OUTAGE_PAGE = "/outage-reports"
OUTAGE_PERMISSION = "outage_reports"
# Tabs that open their own page instead of ``<settings base>?tab=<key>``.
_TAB_PAGES = {MESSAGE_VARIABLES_TAB_KEY: "/message-variables", FAQ_TAB_KEY: FAQ_PAGE, OUTAGE_TAB_KEY: OUTAGE_PAGE}

BOT_AREA = "bot"
CUSTOMER_AREA = "customer"
# ``?tab=customer`` is the list of the «مشتری و سرویس» area; its pages keep their own tab keys.
CUSTOMER_LIST_TAB = "customer"

GroupLayout = tuple[tuple[str, str, tuple[str, ...]], ...]

# (group key, label, tab keys in display order). The bot settings area: what the bot looks like, what it
# says, what it reports, and its own connection.
_GROUP_LAYOUT: GroupLayout = (
    ("look", "ظاهر ربات", ("welcome", "appearance", "brand", "menu", "miniapp")),
    ("texts", "متن‌ها", ("messages", "buttons", "colors", "screens", MESSAGE_VARIABLES_TAB_KEY)),
    ("alerts", "هشدار و گزارش", ("notifications", "daily_report")),
    ("connect", "ربات اختصاصی", ("bot",)),
)
# The «مشتری و سرویس» area: what the customer may do, and how a service reaches them and is handled later.
_CUSTOMER_GROUP_LAYOUT: GroupLayout = (
    ("customer", "مشتری", ("links", "limits", FAQ_TAB_KEY, OUTAGE_TAB_KEY)),
    (
        "service",
        "سرویس",
        ("naming", "qr", "guides", "service_import", "service_actions", CUSTOMER_ALERTS_TAB),
    ),
)
_AREA_LAYOUTS: dict[str, GroupLayout] = {BOT_AREA: _GROUP_LAYOUT, CUSTOMER_AREA: _CUSTOMER_GROUP_LAYOUT}
_CUSTOMER_TAB_KEYS = frozenset(key for _group, _label, keys in _CUSTOMER_GROUP_LAYOUT for key in keys)


# Small tabs about one subject share one entry; each keeps its own ``?tab=`` key, form and save
# button and shows as a section inside the merged tab. (merged key, label, member keys)
_MERGED_TABS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("identity", "هویت ربات", ("welcome", "appearance")),
    ("buttons", "دکمه‌ها", ("buttons", "colors")),
    ("delivery", "تحویل سرویس", ("naming", "qr", "guides")),
    ("customer_services", "سرویس‌های مشتری", ("service_import", "service_actions")),
)
# Old tab keys whose page is now a part of another one; their links still open the page they moved to.
_MOVED_TABS = {"service_cancel": "service_actions"}
# Section names inside a merged tab, where the old tab name no longer fits.
_SECTION_LABELS = {
    "welcome": "خوش‌آمد",
    "appearance": "پروفایل تلگرام",
    "service_import": "افزودن سرویس قبلی",
    "service_actions": "تنظیمات سرویس",
    "buttons": "متن دکمه‌ها",
}


@dataclass(frozen=True, slots=True)
class SettingsTab:
    key: str
    label: str
    href: str | None = None
    sections: tuple[SettingsTab, ...] = ()

    def shows(self, active: str) -> bool:
        """True when ``active`` is this tab or one of its sections."""
        return active == self.key or any(section.key == active for section in self.sections)


@dataclass(frozen=True, slots=True)
class SettingsTabGroup:
    key: str
    label: str
    tabs: tuple[SettingsTab, ...]
    is_active: bool


def can_open_message_variables(staff: dict) -> bool:
    """Same rule as the ``/message-variables`` route, so the tab never points at a denied page."""
    return can_shop(authz_from_staff(staff), MESSAGE_VARIABLES_PERMISSION)


def tabs_with_message_variables(
    tabs: Sequence[tuple[str, str]], staff: dict
) -> list[tuple[str, str]]:
    """``tabs`` plus the message-variables tab when ``staff`` may open that page."""
    merged = list(tabs)
    if can_open_message_variables(staff):
        merged.append(MESSAGE_VARIABLES_TAB)
    return merged


def tabs_with_page_tabs(tabs: Sequence[tuple[str, str]], staff: dict) -> list[tuple[str, str]]:
    """``tabs`` plus every tab with its own page (message variables, FAQ, outage reports) that ``staff`` may open.

    Message variables and FAQ are bot settings of the staff's own shop (``shop_settings``); outage
    reports are opened with their own ``outage_reports`` permission.
    """
    merged = tabs_with_message_variables(tabs, staff)
    if can_open_message_variables(staff):
        merged.append(FAQ_TAB)
    if can_shop(authz_from_staff(staff), OUTAGE_PERMISSION):
        merged.append(OUTAGE_TAB)
    return merged


CUSTOMER_AREA_TITLE = "مشتری و سرویس"
CUSTOMER_AREA_ICON = "users-pair"
BOT_AREA_ICON = "bot"
SETTINGS_HELP_TOPIC = "settings-bot"


@dataclass(frozen=True, slots=True)
class SettingsArea:
    """What a settings page needs to know about its area: the title and icon of its list, and where it lives."""

    key: str
    title: str
    icon: str
    list_href: str
    help: str = SETTINGS_HELP_TOPIC


def settings_area(key: str, *, base: str, bot_title: str) -> SettingsArea:
    """The area ``key`` on a settings page at ``base`` (``/settings`` or ``/shop-settings``)."""
    if key == CUSTOMER_AREA:
        return SettingsArea(CUSTOMER_AREA, CUSTOMER_AREA_TITLE, CUSTOMER_AREA_ICON, f"{base}?tab={CUSTOMER_LIST_TAB}")
    return SettingsArea(BOT_AREA, bot_title, BOT_AREA_ICON, base)


def area_page_tab(tab: str) -> tuple[str, str, bool]:
    """(page tab to render, its area, whether this is the area's list) for a resolved ``?tab=`` value.

    The «مشتری و سرویس» list renders over its first page's context, as the system settings list does.
    """
    if tab == CUSTOMER_LIST_TAB:
        return _CUSTOMER_GROUP_LAYOUT[0][2][0], CUSTOMER_AREA, True
    return tab, settings_area_of(tab), False


def settings_area_of(key: str) -> str:
    """The area a tab key (a page, a section of a merged page, or an area list) belongs to."""
    key = _MOVED_TABS.get(key, key)
    members = next((members for merged, _label, members in _MERGED_TABS if merged == key), (key,))
    if key == CUSTOMER_LIST_TAB or any(member in _CUSTOMER_TAB_KEYS for member in members):
        return CUSTOMER_AREA
    return BOT_AREA


def group_settings_tabs(
    tabs: Sequence[tuple[str, str]], active: str, *, area: str | None = None
) -> tuple[SettingsTabGroup, ...]:
    """Split ``tabs`` into groups, keeping only tabs the caller already holds.

    With ``area`` only that area's groups are built (a tab of the other area never falls into «سایر»);
    without it every area's groups come in order, as the panel search lists them.
    """
    held = [(key, label) for key, label in tabs if area is None or settings_area_of(key) == area]
    layout = _AREA_LAYOUTS[area] if area is not None else (*_GROUP_LAYOUT, *_CUSTOMER_GROUP_LAYOUT)
    available, alias = _merge_tabs({key: SettingsTab(key, label, _TAB_PAGES.get(key)) for key, label in held})
    claimed: set[str] = set()
    groups: list[SettingsTabGroup] = []
    for group_key, label, keys in layout:
        merged_keys = dict.fromkeys(alias.get(key, key) for key in keys)
        members = tuple(available[key] for key in merged_keys if key in available)
        claimed.update(tab.key for tab in members)
        if members:
            groups.append(_build_group(group_key, label, members, active))
    leftovers = tuple(tab for key, tab in available.items() if key not in claimed)
    if leftovers:
        groups.append(_build_group(FALLBACK_GROUP_KEY, FALLBACK_GROUP_LABEL, leftovers, active))
    return tuple(groups)


def resolve_merged_tab(key: str) -> str:
    """The tab key to render for ``key``: a merged tab opens its first section, a moved tab its new page."""
    key = _MOVED_TABS.get(key, key)
    for merged_key, _label, members in _MERGED_TABS:
        if key == merged_key:
            return members[0]
    return key


def _merge_tabs(available: dict[str, SettingsTab]) -> tuple[dict[str, SettingsTab], dict[str, str]]:
    """Fold merged members into one tab placed where its first member was.

    A merge needs at least two members the caller holds; otherwise the tab stays as it was.
    Returns the new tabs by key and a member-key -> merged-key map.
    """
    alias: dict[str, str] = {}
    folded: dict[str, SettingsTab] = {}
    for merged_key, label, members in _MERGED_TABS:
        held = [available[key] for key in members if key in available]
        if len(held) < 2:
            continue
        sections = tuple(SettingsTab(tab.key, _SECTION_LABELS.get(tab.key, tab.label), tab.href) for tab in held)
        folded[held[0].key] = SettingsTab(merged_key, label, None, sections)
        alias.update({tab.key: merged_key for tab in held})
    result: dict[str, SettingsTab] = {}
    for key, tab in available.items():
        if key in folded:
            result[folded[key].key] = folded[key]
        elif key not in alias:
            result[key] = tab
    return result, alias


def _build_group(
    key: str, label: str, members: tuple[SettingsTab, ...], active: str
) -> SettingsTabGroup:
    return SettingsTabGroup(
        key=key,
        label=label,
        tabs=members,
        is_active=any(tab.shows(active) for tab in members),
    )
