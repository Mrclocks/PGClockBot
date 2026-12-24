"""Web panel navigation registry: one list of sections and items for the sidebar and Mini App.

Each item carries the same visibility rule as the route it opens, so the menu never offers a
link that ends in «دسترسی مجاز نیست». Labels follow the panel glossary (docs/NAV_SETTINGS.md).
The phone bottom bar is a view over the built sidebar, so it shows exactly the items, names, active
state and unread dots the sidebar shows.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from app.services.org_principals import DEPTH_TWO
from app.services.pg_user_scope import is_platform_pg_owner
from app.services.settings_tab_groups import (
    BOT_AREA,
    CUSTOMER_AREA,
    CUSTOMER_AREA_ICON,
    CUSTOMER_AREA_TITLE,
    CUSTOMER_LIST_TAB,
    settings_area_of,
)
from app.services.users import PANEL_SETTINGS_KEYS

SYSTEM = "system"
SHOP = "shop"
PG = "pg"

DOT_INBOX = "inbox_alert"
DOT_TICKETS = "tickets_unread"
DOT_CANCEL = "cancel_alert"

# Accessible name of the unread dot per flag.
DOT_LABELS: dict[str, str] = {
    DOT_INBOX: "اعلان خوانده‌نشده",
    DOT_TICKETS: "پیام خوانده‌نشده",
    DOT_CANCEL: "درخواست لغو در انتظار",
}

MARKETING_KEY = "marketing"
# The marketing entry opens the list of the marketing area (app/api/marketing_pages.py).
MARKETING_LIST_HREF = "/marketing"
BROADCAST_KEY = "broadcast"
# Group messages have their own entry in «فروشگاه»: the platform page for the owner, the shop page for a shop.
# Visibility comes from marketing_nav, which mirrors each route's guard, so the hrefs below are the only two.
BROADCAST_HREFS: tuple[str, ...] = ("/broadcast", "/shop-broadcast")
# Campaigns were merged into group messages: their page lights the group-message entry, not «بازاریابی».
CAMPAIGNS_HREF = "/campaigns"
TOOLS_KEY = "tools"
# The tools entry opens the list of the «ابزار و پاکسازی» area (app/api/tools_pages.py); its pages light it too.
TOOLS_LIST_HREF = "/tools"
TOOLS_ACTIVE_PREFIXES: tuple[str, ...] = (TOOLS_LIST_HREF, "/service-cleanup", "/connection-status")
# Bar keys saved by an older release, read as the entry that replaced them.
LEGACY_DOCK_KEYS: dict[str, str] = {"service_cleanup": TOOLS_KEY, "connection_test": TOOLS_KEY}

# Phone bottom bar: dashboard and plans, then the most used pages the viewer may open. The action center
# is not here: it has its own button with a count in the phone header.
# The owner can put other pages first (app/services/mobile_bar.py); these fill whatever is left.
DOCK_SLOTS = 4
DOCK_PRIORITY: tuple[str, ...] = (
    "home", "plans", "finance", "users", "customers", "tickets", "pg_tickets", "pg_users", "pg_overview",
)
# Entries that open the same page for different roles are one choice in the bar settings: choosing the
# first key also brings the others, so the setting works for the owner, shops and PasarGuard staff alike.
DOCK_ALIASES: dict[str, tuple[str, ...]] = {
    "users": ("users", "customers"),
    "tickets": ("tickets", "pg_tickets", "outage_support"),
    "resellers": ("resellers", "my_resellers"),
    "bot_settings": ("bot_settings", "shop_settings"),
    "customer_settings": ("customer_settings", "shop_customer_settings"),
}
# Labels in the settings list, which is one flat list in the panel's dropdown: each must say which page it is.
_DOCK_CHOICE_LABELS: dict[str, str] = {
    "users": "کاربران ربات / مشتریان",
    "bot_settings": "تنظیمات ربات / فروشگاه",
    "pg_users": "کاربران پاسارگارد",
}


@dataclass(frozen=True, slots=True)
class NavViewer:
    """What the sidebar needs to know about the signed-in staff member."""

    role: str
    perms: frozenset[str]
    pg_perms: frozenset[str]
    is_owner: bool
    can_add_representative: bool
    can_manage_representatives: bool
    marketing_hrefs: tuple[str, ...] = ()
    # (label, href) of each tool the viewer may open; the sidebar entry and the panel search read it.
    tool_links: tuple[tuple[str, str], ...] = ()
    can_manage_pg_roles: bool = False
    is_sub_representative: bool = False

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def is_reseller(self) -> bool:
        return self.role == "reseller"

    @property
    def is_pg_staff(self) -> bool:
        return self.role == "pg_staff"

    @property
    def has_bot(self) -> bool:
        return self.is_admin or bool(self.perms) or self.is_reseller

    @property
    def has_pg(self) -> bool:
        return bool(self.pg_perms)


def viewer_from_context(
    staff: Mapping[str, Any] | None,
    identity: Mapping[str, Any] | None,
    *,
    is_owner: bool,
    marketing_sections: Iterable[Any] = (),
    tool_sections: Iterable[Any] = (),
) -> NavViewer:
    staff = staff or {}
    identity = identity or {}
    return NavViewer(
        role=str(staff.get("role") or ""),
        perms=frozenset(str(p) for p in (staff.get("permissions") or [])),
        pg_perms=frozenset(str(p) for p in (staff.get("pg_permissions") or [])),
        is_owner=bool(is_owner),
        can_add_representative=bool(identity.get("can_add_representative")),
        can_manage_representatives=bool(identity.get("can_manage_representatives")),
        marketing_hrefs=tuple(str(s.href) for s in marketing_sections),
        tool_links=tuple((str(s.label), str(s.href)) for s in tool_sections),
        can_manage_pg_roles=is_platform_pg_owner(staff),
        is_sub_representative=staff.get("org_depth") == DEPTH_TWO,
    )


@dataclass(frozen=True, slots=True)
class NavLocation:
    path: str
    tab: str

    def is_panel_settings(self) -> bool:
        # ``system`` is the list of the system settings area (settings_hub.SYSTEM_LIST_TAB).
        return self.path.startswith("/settings") and (self.tab in PANEL_SETTINGS_KEYS or self.tab == "system")


@dataclass(frozen=True, slots=True)
class NavItem:
    key: str
    label: str
    href: str
    icon: str
    active: bool = False
    dot: str = ""
    short: str = ""

    @property
    def short_label(self) -> str:
        """Label for the narrow phone bar; the glossary name unless a shorter one is registered."""
        return self.short or self.label


@dataclass(frozen=True, slots=True)
class NavSection:
    key: str
    label: str
    tone: str
    items: tuple[NavItem, ...]


Rule = Callable[[NavViewer], bool]
ActiveRule = Callable[[NavLocation], bool]


@dataclass(frozen=True, slots=True)
class NavDock:
    """Phone bottom bar: up to ``DOCK_SLOTS`` items; «منو» is lit when the page lives elsewhere."""

    items: tuple[NavItem, ...]
    more_active: bool


@dataclass(frozen=True, slots=True)
class _ItemSpec:
    key: str
    label: str
    href: str
    icon: str
    visible: Rule
    active: ActiveRule
    dot: str = ""
    short: str = ""


def _starts(*prefixes: str) -> ActiveRule:
    return lambda loc: any(loc.path.startswith(p) for p in prefixes)


def _resellers_page(loc) -> bool:
    """«نمایندگان» without the reseller plans' own edit pages, which belong to «پلن‌ها»."""
    return loc.path.startswith("/resellers") and not loc.path.startswith("/resellers/plans")


def _exact(path: str) -> ActiveRule:
    return lambda loc: loc.path == path


def _perm(*keys: str) -> Rule:
    return lambda v: v.is_admin or any(k in v.perms for k in keys)


def _pg(key: str) -> Rule:
    return lambda v: key in v.pg_perms


def _pg_roles_rule(v: NavViewer) -> bool:
    """The roles page opens with the admins page key and then asks for the PasarGuard owner."""
    return "pg_admins" in v.pg_perms and v.can_manage_pg_roles


def _owner(v: NavViewer) -> bool:
    return v.is_owner


def _is_bot_settings_page(loc: NavLocation) -> bool:
    if loc.path.startswith(("/shop-settings", "/message-variables")):
        return True
    return loc.path.startswith("/settings") and not loc.is_panel_settings()


def _bot_settings_active(loc: NavLocation) -> bool:
    return _is_bot_settings_page(loc) and settings_area_of(loc.tab) == BOT_AREA


def _customer_settings_active(loc: NavLocation) -> bool:
    return _is_bot_settings_page(loc) and settings_area_of(loc.tab) == CUSTOMER_AREA


def _shop_settings_rule(v: NavViewer) -> bool:
    return not v.is_owner and "shop_settings" in v.perms


_DASHBOARD = _ItemSpec("home", "امروز", "/home", "home", lambda v: True, _exact("/home"))
_INBOX = _ItemSpec("inbox", "مرکز اقدام", "/inbox", "inbox", lambda v: True, _starts("/inbox"), DOT_INBOX)

# Placeholder: visibility comes from tools_nav (see _tools_item).
_TOOLS = _ItemSpec(TOOLS_KEY, "ابزار و پاکسازی", TOOLS_LIST_HREF, "tools", lambda v: False, lambda loc: False, short="ابزار")
_STAFF_ACTIONS = _ItemSpec("staff_actions", "گزارش کارکنان", "/staff-actions", "receipt",
                           lambda v: v.is_owner or v.role in ("reseller", "principal"), _starts("/staff-actions"))

_SYSTEM_OWNER: tuple[_ItemSpec, ...] = (
    _DASHBOARD,
    _INBOX,
    _TOOLS,
    _STAFF_ACTIONS,
    # Settings close the section, as in the shop section.
    _ItemSpec("system_settings", "تنظیمات سیستم", "/settings?tab=system", "gear", _owner,
              lambda loc: loc.is_panel_settings() or loc.path.startswith("/security")),
)

_SYSTEM_STAFF: tuple[_ItemSpec, ...] = (
    _DASHBOARD,
    _INBOX,
    _ItemSpec("account", "حساب و امنیت", "/security", "sliders", lambda v: True, _starts("/security")),
    _ItemSpec("pg_tickets", "پشتیبانی", "/tickets", "ticket", lambda v: v.is_pg_staff, _starts("/tickets"), DOT_TICKETS),
    _TOOLS,
    _STAFF_ACTIONS,
)

_SHOP_ITEMS: tuple[_ItemSpec, ...] = (
    _ItemSpec("shop_overview", "نمای کلی فروشگاه", "/dashboard", "shield-check", _perm("dashboard"), _exact("/dashboard")),
    # A shop owner's own package belongs with the shop, not with the account section.
    _ItemSpec("my_subscription", "اشتراک من", "/my-subscription", "card",
              lambda v: (v.is_reseller or v.is_sub_representative) and not v.is_owner, _starts("/my-subscription")),
    _ItemSpec("users", "کاربران ربات", "/users", "users", _owner, _starts("/users"), short="کاربران"),
    _ItemSpec("customers", "مشتریان", "/users", "users",
              lambda v: not v.is_owner and "dashboard" in v.perms, _starts("/users")),
    _ItemSpec("my_resellers", "نمایندگان من", "/resellers", "resellers",
              lambda v: not v.is_owner and v.can_add_representative, _resellers_page),
    _ItemSpec("resellers", "نمایندگان", "/resellers", "resellers",
              lambda v: v.is_owner and v.can_manage_representatives, _resellers_page),
    _ItemSpec("finance", "مالی", "/finance", "cart", _perm("orders", "payments"),
              _starts("/finance", "/orders", "/payments", "/service-cancellations", "/emergency", "/reservations",
                      "/receipt-reasons", "/trust", "/deposits"), DOT_CANCEL),
    _ItemSpec("plans", "پلن‌ها", "/plans", "plans", _perm("plans"), _starts("/plans", "/resellers/plans")),
    _ItemSpec("tickets", "پشتیبانی", "/tickets", "ticket",
              lambda v: v.is_owner or "tickets" in v.perms, _starts("/tickets", "/outage-reports"), DOT_TICKETS),
    # A shop's staff with only the outage permission still reach «پشتیبانی», on its outage tab.
    _ItemSpec("outage_support", "پشتیبانی", "/outage-reports", "ticket",
              lambda v: not v.is_owner and "tickets" not in v.perms and "outage_reports" in v.perms,
              _starts("/outage-reports", "/tickets")),
    # Placeholders: href and visibility come from marketing_nav (see _broadcast_item and _marketing_item).
    _ItemSpec(BROADCAST_KEY, "پیام گروهی", "", "broadcast", lambda v: False, lambda loc: False),
    _ItemSpec(MARKETING_KEY, "بازاریابی", "", "megaphone", lambda v: False, lambda loc: False),
    _ItemSpec("customer_settings", CUSTOMER_AREA_TITLE, f"/settings?tab={CUSTOMER_LIST_TAB}", CUSTOMER_AREA_ICON,
              _owner, _customer_settings_active),
    _ItemSpec("shop_customer_settings", CUSTOMER_AREA_TITLE, f"/shop-settings?tab={CUSTOMER_LIST_TAB}",
              CUSTOMER_AREA_ICON, _shop_settings_rule, _customer_settings_active),
    _ItemSpec("bot_settings", "تنظیمات ربات", "/settings", "bot", _owner, _bot_settings_active),
    _ItemSpec("shop_settings", "تنظیمات فروشگاه", "/shop-settings", "bot", _shop_settings_rule, _bot_settings_active),
)

_PG_ITEMS: tuple[_ItemSpec, ...] = (
    _ItemSpec("pg_overview", "نمای کلی پاسارگارد", "/pg", "shield-check", _pg("pg_overview"), _exact("/pg")),
    _ItemSpec("pg_users", "کاربران", "/pg/users", "user", _pg("pg_users"), _starts("/pg/users")),
    _ItemSpec("pg_admins", "ادمین‌ها", "/pg/admins", "shield", _pg("pg_admins"), _starts("/pg/admins")),
    _ItemSpec("pg_roles", "نقش ادمین‌ها", "/pg/roles", "key", _pg_roles_rule, _starts("/pg/roles")),
    _ItemSpec("pg_nodes", "نودها", "/pg/nodes", "nodes", _pg("pg_nodes"), _starts("/pg/nodes")),
    _ItemSpec("pg_groups", "گروه‌ها", "/pg/groups", "group", _pg("pg_groups"), _starts("/pg/groups")),
    _ItemSpec("pg_hosts", "هاست‌ها", "/pg/hosts", "globe", _pg("pg_hosts"), _starts("/pg/hosts")),
    _ItemSpec("pg_templates", "قالب‌ها", "/pg/templates", "template", _pg("pg_templates"), _starts("/pg/templates")),
    _ItemSpec("pg_inbounds", "اینباندها", "/pg/inbounds", "inbound", _pg("pg_inbounds"), _starts("/pg/inbounds")),
)

def _items(specs: Iterable[_ItemSpec], viewer: NavViewer, loc: NavLocation) -> list[NavItem]:
    items: list[NavItem] = []
    for spec in specs:
        if spec.key in _DYNAMIC_ITEMS:
            item = _DYNAMIC_ITEMS[spec.key](spec, viewer, loc)
            if item is not None:
                items.append(item)
        elif spec.visible(viewer):
            items.append(NavItem(spec.key, spec.label, spec.href, spec.icon, bool(spec.active(loc)), spec.dot, spec.short))
    return items


def _broadcast_item(spec: _ItemSpec, viewer: NavViewer, loc: NavLocation) -> NavItem | None:
    """The group-message page the viewer may open (platform or shop), as its own entry."""
    href = next((h for h in BROADCAST_HREFS if h in viewer.marketing_hrefs), None)
    if href is None:
        return None
    return NavItem(spec.key, spec.label, href, spec.icon, loc.path.startswith((href, CAMPAIGNS_HREF)))


def _marketing_item(spec: _ItemSpec, viewer: NavViewer, loc: NavLocation) -> NavItem | None:
    """One entry for every other marketing section the viewer may open; it opens the list of those sections."""
    # Campaigns open from the group-message page when the viewer has one; otherwise they stay in this list.
    has_group_page = any(href in viewer.marketing_hrefs for href in BROADCAST_HREFS)
    nested = (*BROADCAST_HREFS, CAMPAIGNS_HREF) if has_group_page else BROADCAST_HREFS
    hrefs = [href for href in viewer.marketing_hrefs if href not in nested]
    if not hrefs:
        return None
    paths = (MARKETING_LIST_HREF, *(href.split("?")[0] for href in hrefs))
    active = any(loc.path.startswith(path) for path in paths)
    return NavItem(spec.key, spec.label, MARKETING_LIST_HREF, spec.icon, active)


def _tools_item(spec: _ItemSpec, viewer: NavViewer, loc: NavLocation) -> NavItem | None:
    """One entry for the «ابزار و پاکسازی» area when the viewer may open at least one of its tools."""
    if not viewer.tool_links:
        return None
    active = loc.path.startswith(TOOLS_ACTIVE_PREFIXES)
    return NavItem(spec.key, spec.label, spec.href, spec.icon, active, short=spec.short)


_DYNAMIC_ITEMS: dict[str, Callable[[_ItemSpec, NavViewer, NavLocation], NavItem | None]] = {
    BROADCAST_KEY: _broadcast_item,
    MARKETING_KEY: _marketing_item,
    TOOLS_KEY: _tools_item,
}


def build_sidebar(viewer: NavViewer, *, path: str, tab: str = "") -> tuple[NavSection, ...]:
    """Sidebar sections for ``viewer`` at ``path`` (``tab`` is the ``?tab=`` value, if any)."""
    loc = NavLocation(path=path or "/", tab=tab or "")
    system_specs = _SYSTEM_OWNER if viewer.is_owner else _SYSTEM_STAFF
    sections = [NavSection(SYSTEM, "سیستم" if viewer.is_owner else "حساب", "home",
                           tuple(_items(system_specs, viewer, loc)))]
    if viewer.has_bot:
        sections.append(NavSection(SHOP, "فروشگاه", "bot", tuple(_items(_SHOP_ITEMS, viewer, loc))))
    pg_items = tuple(_items(_PG_ITEMS, viewer, loc))
    if viewer.has_pg or pg_items:
        sections.append(NavSection(PG, "پاسارگارد", "pg", pg_items))
    return tuple(sections)


def dock_order(preferred: Iterable[str] = ()) -> tuple[str, ...]:
    """Bar keys in order: the configured choices (with their role aliases), then ``DOCK_PRIORITY``."""
    order: list[str] = []
    for key in (*preferred, *DOCK_PRIORITY):
        for alias in DOCK_ALIASES.get(key, (key,)):
            if alias not in order:
                order.append(alias)
    return tuple(order)


def build_dock(sections: Iterable[NavSection], preferred: Iterable[str] = ()) -> NavDock:
    """Phone bottom bar for the sidebar ``sections`` the viewer was given.

    Items come in ``dock_order(preferred)``: pages the viewer may not open are skipped and the default order
    fills the rest. A second entry for a page already in the bar (PasarGuard staff who also hold the shop's
    ticket right see «پشتیبانی» twice in the sidebar) is skipped."""
    by_key = {item.key: item for section in sections for item in section.items}
    items: list[NavItem] = []
    hrefs: set[str] = set()
    for key in dock_order(preferred):
        item = by_key.get(key)
        if item is None or item.href in hrefs:
            continue
        items.append(item)
        hrefs.add(item.href)
    items = tuple(items[:DOCK_SLOTS])
    return NavDock(items=items, more_active=not any(item.active for item in items))


@dataclass(frozen=True, slots=True)
class DockChoice:
    """A page the owner can put in the phone bar, with the sidebar section it belongs to."""

    key: str
    label: str
    section: str


def dock_choices() -> tuple[DockChoice, ...]:
    """Every sidebar page once, in sidebar order, for the bar settings; role aliases fold into one choice."""
    folded = {alias for keys in DOCK_ALIASES.values() for alias in keys[1:]}
    groups = (("سیستم", (*_SYSTEM_OWNER, *_SYSTEM_STAFF)), ("فروشگاه", _SHOP_ITEMS), ("پاسارگارد", _PG_ITEMS))
    choices: list[DockChoice] = []
    seen: set[str] = set()
    for section, specs in groups:
        for spec in specs:
            if spec.key in folded or spec.key in seen:
                continue
            seen.add(spec.key)
            choices.append(DockChoice(spec.key, _DOCK_CHOICE_LABELS.get(spec.key, spec.label), section))
    return tuple(choices)


_ALL_SPECS: dict[str, _ItemSpec] = {
    s.key: s for s in (*_SYSTEM_OWNER, *_SYSTEM_STAFF, *_SHOP_ITEMS, *_PG_ITEMS) if s.key not in _DYNAMIC_ITEMS
}

# Mini App «پنل وب» shortcuts in display order: (id the Mini App script knows, registry key).
MINIAPP_OWNER_SHORTCUTS: tuple[tuple[str, str], ...] = (
    ("resellers", "resellers"),
    ("finance", "finance"),
    ("users", "users"),
    ("tickets", "tickets"),
    ("dashboard", "shop_overview"),
)
MINIAPP_RESELLER_SHORTCUTS: tuple[tuple[str, str], ...] = (
    ("home", "home"),
    ("finance", "finance"),
    ("tickets", "tickets"),
    ("shop", "shop_settings"),
)


def miniapp_shortcuts(pairs: Iterable[tuple[str, str]]) -> list[dict[str, str]]:
    """Shortcut links with the sidebar's own labels and paths."""
    return [{"id": link_id, "label": _ALL_SPECS[key].label, "path": _ALL_SPECS[key].href} for link_id, key in pairs]


def sidebar_for_template(
    staff: Mapping[str, Any] | None,
    identity: Mapping[str, Any] | None,
    is_owner: bool,
    marketing_sections: Iterable[Any],
    path: str,
    tab: str,
    tool_sections: Iterable[Any] = (),
) -> tuple[NavSection, ...]:
    """Jinja entry point used by ``base.html``."""
    viewer = viewer_from_context(
        staff, identity, is_owner=is_owner, marketing_sections=marketing_sections or (),
        tool_sections=tool_sections or (),
    )
    return build_sidebar(viewer, path=path, tab=tab)
