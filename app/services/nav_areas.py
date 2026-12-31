"""The five areas of the web panel and the two list pages behind them (DESIGN_SYSTEM.md §7).

The sidebar registry (``panel_nav``) stays the one list of pages and their visibility rules. Here the items a
viewer already holds are gathered into a few areas — «خانه», «مشتری‌ها», «مالی», «فروشگاه» and «تنظیمات» — for the
desktop sidebar and the phone bar, and into the rows of the «فروشگاه» and «تنظیمات» lists. Every item lands in
exactly one area; one that no area claims is a row of «تنظیمات», so no page can ever become unreachable.

The PasarGuard users of a representative are the subscriptions of their own customers, so a shop finds them in
«مشتری‌ها» beside the people of the bot, whether or not the other PasarGuard pages are open to it. The owner sees the
users of every shop there, which are not the owner's customers, so for the owner they stay a page of PasarGuard.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from app.services.finance_tabs import PAYMENT_SETTINGS_HREF, WAITING_TAB, finance_tab_access, open_finance_page
from app.services.marketing_nav import marketing_store_sections, store_row_href
from app.services.nav_work_counts import NO_WORK, WorkCounts
from app.services.panel_nav import CHILD_PLANS_HREF, DOCK_ALIASES, DOCK_SLOTS, DOT_CANCEL, MARKETING_KEY, NavItem, NavSection, sidebar_for_template
from app.services.representative_rights import staff_may_manage_children
from app.services.settings_hub import ASSISTANT_TAB, OWN_TABS, SECURITY_HREF, SECURITY_LABEL, UPDATE_TAB, HubRow, HubSection, own_row
from app.services.store_state import sells_to_resellers

HOME = "home"
CUSTOMERS = "customers"
FINANCE = "finance"
STORE = "store"
PASARGUARD = "pg"
SETTINGS = "settings"

STORE_HREF = "/store"
SETTINGS_LIST_HREF = "/panel-settings"
HOME_HREF = "/home"
PG_STRUCTURE_HREF = "/pg/structure"
# The PasarGuard users: the «اشتراک‌ها» of a shop.
SUBSCRIPTIONS = "pg_users"


@dataclass(frozen=True, slots=True)
class NavArea:
    """One entry of the sidebar and the phone bar; ``members`` are the pages it holds for this viewer."""

    key: str
    label: str
    href: str
    icon: str
    tone: str
    members: tuple[NavItem, ...]
    active: bool

    @property
    def dots(self) -> tuple[str, ...]:
        """Unread flags of the area's pages, each once."""
        return tuple(dict.fromkeys(item.dot for item in self.members if item.dot))


@dataclass(frozen=True, slots=True)
class BarItem:
    """One button of the phone bar: an area, or a page the owner chose for the bar."""

    label: str
    href: str
    icon: str
    active: bool
    dots: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PhoneBar:
    items: tuple[BarItem, ...]


@dataclass(frozen=True, slots=True)
class _AreaSpec:
    key: str
    label: str
    icon: str
    tone: str
    members: tuple[str, ...]
    # The area's own list page; ``""`` opens its first page and shows the others as tabs.
    href: str = ""


_HOME_AREA = _AreaSpec(HOME, "خانه", "home", "orange", ("home", "inbox"), HOME_HREF)
_WORK_AREAS: tuple[_AreaSpec, ...] = (
    _AreaSpec(CUSTOMERS, "مشتری‌ها", "users", "blue",
              ("users", "customers", SUBSCRIPTIONS, "resellers", "my_resellers", "tickets", "pg_tickets", "outage_support")),
    _AreaSpec(FINANCE, "مالی", "coins", "green", ("finance", "shop_overview")),
    _AreaSpec(STORE, "فروشگاه", "shop", "violet", ("plans", "broadcast", MARKETING_KEY), STORE_HREF),
)
_PG_AREA = _AreaSpec(PASARGUARD, "پاسارگارد", "nodes", "cyan", ())
_SETTINGS_AREA = _AreaSpec(SETTINGS, "تنظیمات", "gear", "gray", (), SETTINGS_LIST_HREF)
_PG_PREFIX = "pg_"
_PEOPLE_PAGES = ("users", "customers")
# The customers page of a shop; the owner's own is «users».
_SHOP_PEOPLE = "customers"

# Tabs above the pages of the customers area: the page's own name, short enough for three in one strip.
_TAB_LABELS = {"users": "کاربران", "customers": "کاربران", "resellers": "نمایندگان", "my_resellers": "زیرمجموعه‌ها",
               SUBSCRIPTIONS: "اشتراک‌ها"}


def _area(spec: _AreaSpec, items: tuple[NavItem, ...], *, path: str) -> NavArea:
    href = spec.href or items[0].href
    label, icon = spec.label, spec.icon
    if len(items) == 1 and not spec.href and spec.key != FINANCE and items[0].key not in _PEOPLE_PAGES:
        # An area with one page is that page: a colleague who only answers tickets sees «پشتیبانی».
        label, icon = items[0].short_label, items[0].icon
    active = any(item.active for item in items) or (bool(spec.href) and path.startswith(spec.href))
    return NavArea(spec.key, label, href, icon, spec.tone, items, active)


def build_areas(sections: Iterable[NavSection], *, path: str = "") -> tuple[NavArea, ...]:
    """The areas for the sidebar ``sections`` a viewer was given, in display order; an empty one is left out.

    PasarGuard is an area of its own only for someone who has no shop here; for a shop its pages open from
    «تنظیمات», where the server settings are.
    """
    items = [item for section in sections for item in section.items]
    by_key = {item.key: item for item in items}
    has_people = any(key in by_key for key in _PEOPLE_PAGES)
    has_subscriptions = _SHOP_PEOPLE in by_key
    pg_items = tuple(
        item for item in items
        if item.key.startswith(_PG_PREFIX) and item.key != "pg_tickets" and not (has_subscriptions and item.key == SUBSCRIPTIONS)
    )
    home_items = tuple(by_key[k] for k in _HOME_AREA.members if k in by_key)
    if pg_items and "pg_tickets" in by_key:
        # A PasarGuard-only colleague: the home address sends them to the overview, which has its own area.
        items = [item for item in items if item.key != "home"]
        home_items = ()
    areas = [_area(_HOME_AREA, home_items, path=path)] if home_items else []
    work = []
    for spec in _WORK_AREAS:
        members = tuple(by_key[key] for key in spec.members if key in by_key and (key != SUBSCRIPTIONS or has_subscriptions))
        if spec.key == FINANCE and "finance" not in by_key:
            # The shop overview opens from «گزارش»; without the finance pages it stays a row of «تنظیمات».
            continue
        if members:
            work.append(_area(spec, members, path=path))
    has_shop = has_people or any(area.key in (FINANCE, STORE) for area in work)
    if pg_items and not has_shop:
        areas.append(_area(_PG_AREA, pg_items, path=path))
    areas.extend(work)
    claimed = {item.key for area in areas for item in area.members}
    rest = tuple(item for item in items if item.key not in claimed)
    settings = _area(_SETTINGS_AREA, rest, path=path)
    if not any(area.active for area in areas):
        # Every other page of the panel (its rows, and pages no menu names) belongs to «تنظیمات».
        settings = replace(settings, active=True)
    areas.append(settings)
    return tuple(areas)


def area_tabs(areas: Iterable[NavArea], key: str) -> tuple[BarItem, ...]:
    """The strip above the pages of an area without a list of its own; empty when there is nothing to choose."""
    area = next((a for a in areas if a.key == key), None)
    if area is None or len(area.members) < 2:
        return ()
    return tuple(
        BarItem(_TAB_LABELS.get(item.key, item.short_label), item.href, item.icon, item.active, (item.dot,) if item.dot else ())
        for item in area.members
    )


def build_phone_bar(
    areas: tuple[NavArea, ...], sections: Iterable[NavSection] = (), preferred: Iterable[str] = ()
) -> PhoneBar:
    """The phone bar: the areas, or the owner's chosen pages first and areas in the places left.

    ``preferred`` is the saved order of an earlier release or of the bar settings. «تنظیمات» always closes the
    bar, and its list names every area the bar has no room for (``hidden_areas``).
    """
    by_key = {item.key: item for section in sections for item in section.items}
    chosen: list[BarItem] = []
    for key in preferred:
        item = next((by_key[alias] for alias in DOCK_ALIASES.get(key, (key,)) if alias in by_key), None)
        if item is not None:
            chosen.append(BarItem(item.short_label, item.href, item.icon, item.active, (item.dot,) if item.dot else ()))
    chosen_hrefs = {item.href for item in chosen}
    area_items = [BarItem(a.label, a.href, a.icon, a.active, a.dots) for a in areas[:-1] if a.href not in chosen_hrefs]
    items = (chosen + area_items)[:DOCK_SLOTS]
    last = areas[-1]
    lit = any(item.active for item in items)
    if chosen and lit:
        # One light at a time: a chosen page wins over the area that also holds it.
        first = next(i for i, item in enumerate(items) if item.active)
        items = [replace(item, active=i == first) for i, item in enumerate(items)]
    items.append(BarItem(last.label, last.href, last.icon, not lit, last.dots))
    return PhoneBar(tuple(items))


# PasarGuard pages opened every day keep a tab; the rest is the «ساختار» list.
_PG_TABS: tuple[str, ...] = ("pg_overview", "pg_users", "pg_nodes")
_PG_ROWS: dict[str, str] = {
    "pg_groups": "دسترسی کاربر به اینباندها",
    "pg_hosts": "آدرس‌هایی که مشتری در کانفیگ می‌بیند",
    "pg_templates": "الگوی آمادهٔ ساخت کاربر",
    "pg_inbounds": "فهرست اینباندهای هستهٔ پاسارگارد",
    "pg_admins": "چه کسی وارد پاسارگارد شود و با چه سقفی",
    "pg_roles": "هر نقش چه کارهایی می‌تواند بکند",
}
_PG_TAB_LABELS = {"pg_overview": "نمای کلی"}


def _pg_items(sections: Iterable[NavSection]) -> dict[str, NavItem]:
    return {
        item.key: item
        for section in sections
        for item in section.items
        if item.key.startswith(_PG_PREFIX) and item.key != "pg_tickets"
    }


def pg_tabs(sections: Iterable[NavSection], *, path: str = "") -> tuple[BarItem, ...]:
    """The strip above every PasarGuard page: overview, users, nodes and the list of the rest."""
    items = _pg_items(sections)
    if any(item.key == _SHOP_PEOPLE for section in sections for item in section.items):
        # The users of a representative are their «اشتراک‌ها», a tab of «مشتری‌ها».
        items.pop(SUBSCRIPTIONS, None)
    tabs = [
        BarItem(_PG_TAB_LABELS.get(key, items[key].label), items[key].href, items[key].icon, items[key].active)
        for key in _PG_TABS
        if key in items
    ]
    rest = [items[key] for key in _PG_ROWS if key in items]
    if len(rest) == 1:
        tabs.append(BarItem(rest[0].label, rest[0].href, rest[0].icon, rest[0].active))
    elif rest:
        active = path.startswith(PG_STRUCTURE_HREF) or any(item.active for item in rest)
        tabs.append(BarItem("ساختار", PG_STRUCTURE_HREF, "sliders", active))
    return tuple(tabs) if len(tabs) > 1 else ()


def pg_structure_sections(sections: Iterable[NavSection]) -> tuple[HubSection, ...]:
    """Rows of the «ساختار» list: the PasarGuard pages without a tab of their own."""
    items = _pg_items(sections)
    rows = tuple(
        HubRow(items[key].label, items[key].href, text, items[key].icon) for key, text in _PG_ROWS.items() if key in items
    )
    return (HubSection("ساختار پاسارگارد", rows),) if rows else ()


# The settings page behind the gear of a section: the registry items that lead to it (the first one the viewer holds
# decides whether there is a gear), and the page itself when it is not the item's own.
_BOT_SETTINGS = ("bot_settings", "shop_settings")
_CUSTOMER_SETTINGS = ("customer_settings", "shop_customer_settings")
_GEARS: dict[str, tuple[tuple[str, ...], str, str]] = {
    "users": (_CUSTOMER_SETTINGS, "", ""),
    "resellers": (("system_settings",), "/resellers/settings", ""),
    "plans": (_CUSTOMER_SETTINGS, "", "delivery"),
    "reseller_plans": (("system_settings",), "/resellers/settings", ""),
    "payg": (("system_settings",), "/resellers/settings?section=payg", ""),
    "inbox": (_BOT_SETTINGS, "", "notifications"),
    "pg": (("system_settings",), "/settings", "bot"),
}


def section_settings(sections: Iterable[NavSection], page: str) -> str:
    """Address of the settings page that belongs to ``page``; ``""`` for a viewer who may not open it."""
    keys, own_path, tab = _GEARS[page]
    held = next((item for section in sections for item in section.items if item.key in keys), None)
    if held is None:
        return ""
    path = own_path or (held.href.partition("?")[0] if tab else held.href)
    return f"{path}?tab={tab}" if tab else path


@dataclass(frozen=True, slots=True)
class PanelNav:
    """Everything the page frame needs to draw the menus for one viewer on one page."""

    sections: tuple[NavSection, ...]
    areas: tuple[NavArea, ...]
    bar: PhoneBar
    path: str = ""
    # Area key to the pages listed under it in the sidebar; an area that is one page has no entry.
    pages: Mapping[str, tuple[BarItem, ...]] = field(default_factory=dict)

    def settings_of(self, page: str) -> str:
        """Where the gear in the header of ``page`` leads; ``""`` leaves the gear out."""
        return section_settings(self.sections, page)

    def page_name(self, area_key: str) -> str:
        """The open page as the sidebar names it under the open area ``area_key``; ``""`` when the sidebar does not.

        The sidebar then already shows the pages of the strip, so on a wide screen the strip is left out and this name
        stands in the header (DESIGN_SYSTEM.md §7).
        """
        if not any(area.key == area_key and area.active for area in self.areas):
            return ""
        return next((page.label for page in self.pages.get(area_key, ()) if page.active), "")

    @property
    def customer_tabs(self) -> tuple[BarItem, ...]:
        return area_tabs(self.areas, CUSTOMERS)

    @property
    def pg_tabs(self) -> tuple[BarItem, ...]:
        return pg_tabs(self.sections, path=self.path)

    @property
    def _behind_structure(self) -> bool:
        """This page is one of the rows of «ساختار», so it leads back there and has no strip of its own."""
        rows = [item for key, item in _pg_items(self.sections).items() if key in _PG_ROWS]
        return len(rows) > 1 and any(item.active for item in rows)

    @property
    def pg_page_tabs(self) -> tuple[BarItem, ...]:
        return () if self._behind_structure else self.pg_tabs

    @property
    def pg_back(self) -> str:
        if self._behind_structure:
            return PG_STRUCTURE_HREF
        return SETTINGS_LIST_HREF if self.pg_under_settings else ""

    @property
    def pg_back_label(self) -> str:
        return "ساختار" if self._behind_structure else "تنظیمات"

    @property
    def customers_title(self) -> str:
        """The title above the area's pages; ``""`` when the area is one other page that keeps its own name."""
        area = next((a for a in self.areas if a.key == CUSTOMERS), None)
        if area is None or (len(area.members) == 1 and area.members[0].key not in _PEOPLE_PAGES):
            return ""
        return area.label

    @property
    def has_subscriptions(self) -> bool:
        """The PasarGuard users are the «اشتراک‌ها» tab of this viewer's «مشتری‌ها»."""
        return any(area.key == CUSTOMERS and any(item.key == SUBSCRIPTIONS for item in area.members) for area in self.areas)

    @property
    def has_people(self) -> bool:
        """The viewer has customers of their own, so a PasarGuard user may be one's service."""
        return any(item.key in _PEOPLE_PAGES for section in self.sections for item in section.items)

    @property
    def pg_under_settings(self) -> bool:
        return all(area.key != PASARGUARD for area in self.areas)


def panel_nav(
    staff: Mapping[str, Any] | None,
    identity: Mapping[str, Any] | None,
    *,
    is_owner: bool,
    marketing_sections: Iterable[Any] = (),
    tool_sections: Iterable[Any] = (),
    bar_order: Iterable[str] = (),
    path: str = "",
    tab: str = "",
    work: WorkCounts = NO_WORK,
) -> PanelNav:
    sections = sidebar_for_template(
        staff, identity, is_owner, marketing_sections, path, tab, tool_sections=tool_sections
    )
    areas = build_areas(sections, path=path)
    pages = area_pages(
        areas, sections, staff or {}, is_owner=is_owner, marketing_sections=tuple(marketing_sections), path=path, tab=tab,
        work=work,
    )
    return PanelNav(sections, areas, build_phone_bar(areas, sections, tuple(bar_order)), path, pages)


def hidden_areas(areas: tuple[NavArea, ...], bar: PhoneBar) -> tuple[NavArea, ...]:
    """Areas the phone bar does not show because chosen pages took their places."""
    shown = {item.href for item in bar.items}
    return tuple(area for area in areas if area.href not in shown)


# --- the «فروشگاه» list -------------------------------------------------------------------------------------

# Label, address and icon of the rows that open one part of the plans page.
_PLAN_ROWS: tuple[HubRow, ...] = (
    HubRow("پلن‌ها", "/plans", "", "plans"),
    HubRow("پلن نماینده", "/plans?tab=resellers", "", "resellers"),
    HubRow("پلن زیرمجموعه", CHILD_PLANS_HREF, "", "resellers"),
    HubRow("حجم و زمان", "/plans?tab=packs", "", "plus"),
)
_RESELLER_PLANS_HREF = "/plans?tab=resellers"


def store_sections(
    areas: Iterable[NavArea], marketing: tuple[HubSection, ...], *, reseller_plans: bool = False, child_plans: bool = False
) -> tuple[HubSection, ...]:
    """Rows of «فروشگاه»: what is sold, then the marketing sections (``marketing_store_sections``)."""
    store = next((a for a in areas if a.key == STORE), None)
    if store is None:
        return ()
    has_plans = any(item.key == "plans" for item in store.members)
    closed = {href for href, is_open in ((_RESELLER_PLANS_HREF, reseller_plans), (CHILD_PLANS_HREF, child_plans)) if not is_open}
    rows = tuple(row for row in _PLAN_ROWS if has_plans and row.href not in closed)
    head = (HubSection("چیزی که می‌فروشید", rows),) if rows else ()
    return head + marketing


# --- the «تنظیمات» list -------------------------------------------------------------------------------------

# A door to the payment settings, which live behind the gear of «مالی»; whoever edits the shop's settings may open them.
_PAYMENT_ROW = "payment_settings"
_PAYMENT_ROW_OF = frozenset({"bot_settings", "shop_settings"})
_PAYMENT_SETTINGS = HubRow("پرداخت و کارت بانکی", PAYMENT_SETTINGS_HREF, "کارت، درگاه، ارز دیجیتال و قانون‌های پرداخت", "card")

_SECURITY_ROW = "security"
# The owner's own pages, which no item of the sidebar registry leads to.
_OWNER_ROWS = {
    **{tab.key: own_row(tab) for tab in OWN_TABS},
    _SECURITY_ROW: HubRow(SECURITY_LABEL, SECURITY_HREF, "نام کاربری، رمز و ورود دومرحله‌ای", "shield"),
}

# Group, then per item: the row's own label (``""`` keeps the item's) and one line on what is inside.
_SETTINGS_ROWS: tuple[tuple[str, tuple[tuple[str, str, str], ...]], ...] = (
    ("حساب من", (
        ("my_subscription", "", "پلن، حجم مانده و تمدید اشتراک شما"),
        ("shop_overview", "", "آمار فروش و کاربران فروشگاه"),
    )),
    ("ربات و مشتری", (
        ("bot_settings", "", "خوش‌آمد، منو، متن‌ها، رنگ‌ها و اعلان‌ها"),
        ("shop_settings", "", "خوش‌آمد، منو، متن‌ها، رنگ‌ها و اعلان‌ها"),
        ("customer_settings", "", "لینک‌ها، قوانین، تحویل و تمدید سرویس"),
        ("shop_customer_settings", "", "لینک‌ها، قوانین، تحویل و تمدید سرویس"),
        (_PAYMENT_ROW, "", ""),
    )),
    ("سرور و نگهداری", (
        ("pg_overview", "پاسارگارد", "وضعیت سرور، نودها و ساختار"),
        (UPDATE_TAB.key, "", ""),
        ("system_settings", "", "بکاپ، دامنه، ظاهر پنل و پروکسی"),
        ("tools", "", "پاکسازی، سلامت سیستم و نگهداری"),
    )),
    ("پنل من", (
        (ASSISTANT_TAB.key, "", ""),
        ("staff_actions", "", "چه کسی چه کاری کرده است"),
        ("account", "", "نام کاربری، رمز و ورود دومرحله‌ای"),
        (_SECURITY_ROW, "", ""),
    )),
)
_OTHER_GROUP = "بیشتر"
# One line for the areas the phone's bar has no place for; an area that is only one page says what that page is.
_AREA_NOTES = {
    HOME: "آمار امروز و کارهای منتظر",
    CUSTOMERS: "کاربران و پشتیبانی",
    FINANCE: "گزارش، سفارش و پرداخت",
    STORE: "پلن‌ها، تخفیف و بازاریابی",
    PASARGUARD: "وضعیت سرور، نودها و کاربران",
}
_LONE_PAGE_NOTES = {
    "users": "مشتری‌ها و سرویس‌هایشان",
    "customers": "مشتری‌ها و سرویس‌هایشان",
    "resellers": "نماینده‌ها و پلنشان",
    "my_resellers": "زیرمجموعه‌ها و سهمشان",
    "tickets": "پیام‌های مشتری‌ها",
    "pg_tickets": "پیام‌های مشتری‌ها",
    "outage_support": "گزارش‌های قطعی",
}


def _area_note(area: NavArea) -> str:
    lone = area.members[0].key if len(area.members) == 1 else ""
    return _LONE_PAGE_NOTES.get(lone) or _AREA_NOTES[area.key]


def settings_sections(
    areas: tuple[NavArea, ...], *, bar: PhoneBar | None = None, is_owner: bool = False
) -> tuple[HubSection, ...]:
    """Rows of «تنظیمات»: every page of the area, in groups; nothing the viewer holds is left out."""
    members = {item.key: item for item in areas[-1].members}
    sections: list[HubSection] = []
    if bar is not None:
        missing = hidden_areas(areas, bar)
        if missing:
            sections.append(HubSection("بخش‌های پنل", tuple(
                HubRow(area.label, area.href, _area_note(area), area.icon) for area in missing
            )))
    # One row opens PasarGuard; its other pages open from the strip above every PasarGuard page.
    pg_items = [item for key, item in members.items() if key.startswith(_PG_PREFIX)]
    shown: set[str] = {item.key for item in pg_items}
    if pg_items:
        members.setdefault("pg_overview", replace(pg_items[0], key="pg_overview"))
    fixed = dict(_OWNER_ROWS) if is_owner else {}
    if _PAYMENT_ROW_OF & members.keys() and any(area.key == FINANCE for area in areas):
        fixed[_PAYMENT_ROW] = _PAYMENT_SETTINGS
    for label, specs in _SETTINGS_ROWS:
        rows = []
        for key, own_label, description in specs:
            if key in fixed:
                rows.append(fixed[key])
            item = members.get(key)
            if item is not None:
                shown.add(key)
                rows.append(HubRow(own_label or item.label, item.href, description, item.icon))
        if rows:
            sections.append(HubSection(label, tuple(rows)))
    rest = tuple(HubRow(item.label, item.href, "", item.icon) for key, item in members.items() if key not in shown)
    if rest:
        sections.append(HubSection(_OTHER_GROUP, rest))
    return tuple(sections)


# --- the pages under each area in the sidebar ----------------------------------------------------------------


def _finance_area_pages(
    area: NavArea, staff: Mapping[str, Any], *, path: str, tab: str, work: WorkCounts
) -> tuple[BarItem, ...]:
    """The strip of «مالی» as rows; «منتظر» leads to the first kind with open work, like its tab."""
    if all(item.key != "finance" for item in area.members):
        return ()
    access = finance_tab_access(dict(staff))
    shown = open_finance_page(path, tab, access)
    return tuple(
        BarItem(page.label, access.waiting_href(work), "", page.key == shown, (DOT_CANCEL,)) if page.key == WAITING_TAB
        else BarItem(page.label, page.href, "", page.key == shown)
        for page in access.pages()
    )


def _store_area_pages(
    areas: tuple[NavArea, ...], staff: Mapping[str, Any], marketing: tuple[Any, ...], *, path: str, tab: str
) -> tuple[BarItem, ...]:
    """The rows of the «فروشگاه» list; the row that leads to the open page is lit."""
    hub = store_sections(
        areas, marketing_store_sections(marketing),
        reseller_plans=sells_to_resellers(staff), child_plans=staff_may_manage_children(staff),
    )
    shown = store_row_href(marketing, path, tab)
    if path.startswith("/resellers/plans"):
        shown = _RESELLER_PLANS_HREF
    elif path.startswith(CHILD_PLANS_HREF):
        shown = CHILD_PLANS_HREF
    elif path.startswith("/plans"):
        shown = next((row.href for row in _PLAN_ROWS if row.href == f"/plans?tab={tab}"), "/plans")
    return tuple(BarItem(row.label, row.href, row.icon, row.href == shown) for section in hub for row in section.rows)


def _settings_area_pages(areas: tuple[NavArea, ...], *, path: str, tab: str, is_owner: bool) -> tuple[BarItem, ...]:
    """The rows of the «تنظیمات» list. One row is lit: the most exact one for the open address."""
    rows = [row for section in settings_sections(areas, is_owner=is_owner) for row in section.rows]
    lit = {item.href for item in areas[-1].members if item.active}
    if any(item.active and item.key.startswith(_PG_PREFIX) for item in areas[-1].members) or path == PG_STRUCTURE_HREF:
        lit.update(row.href for row in rows if row.label == "پاسارگارد")
    # These rows are inside the address of «تنظیمات سیستم», so they are lit in its place.
    if is_owner:
        address = f"{path}?tab={tab}"
        lit = next(({row.href} for row in _OWNER_ROWS.values() if address.startswith(row.href)), lit)
    return tuple(BarItem(row.label, row.href, row.icon, row.href in lit) for row in rows)


def area_pages(
    areas: tuple[NavArea, ...],
    sections: Iterable[NavSection],
    staff: Mapping[str, Any],
    *,
    is_owner: bool,
    marketing_sections: tuple[Any, ...] = (),
    path: str = "",
    tab: str = "",
    work: WorkCounts = NO_WORK,
) -> dict[str, tuple[BarItem, ...]]:
    """The pages under each area of the sidebar, from the same strips and lists the pages themselves show.

    An area with fewer than two pages is left out: opening it would only repeat its own name.
    """
    pages: dict[str, tuple[BarItem, ...]] = {}
    for area in areas:
        if area.key == CUSTOMERS:
            pages[area.key] = area_tabs(areas, CUSTOMERS)
        elif area.key == FINANCE:
            pages[area.key] = _finance_area_pages(area, staff, path=path, tab=tab, work=work)
        elif area.key == STORE:
            pages[area.key] = _store_area_pages(areas, staff, marketing_sections, path=path, tab=tab)
        elif area.key == PASARGUARD:
            pages[area.key] = pg_tabs(sections, path=path)
        elif area.key == SETTINGS:
            pages[area.key] = _settings_area_pages(areas, path=path, tab=tab, is_owner=is_owner)
    return {key: rows for key, rows in pages.items() if len(rows) > 1}
