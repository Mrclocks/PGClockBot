"""Which tools of the «ابزار و پاکسازی» area a signed-in staff member may open, and the area's list page.

The area gathers the cleanup and maintenance pages that used to sit in different places (the service
cleanup page, the order cleanup tab of the finance settings, the backup settings). Each row is shown only
when the route it opens would admit the staff member, using that route's own scope function, so the list
and the sidebar never offer a link that ends in a refusal and never reveal a tool the route would refuse.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.services.authz import authz_from_staff, can_shop
from app.services.order_purge import purge_scope
from app.services.platform_identity import is_explicit_owner_staff
from app.services.service_cleanup import cleanup_scope
from app.services.settings_hub import HubRow, HubSection, SettingsNav, area_nav
from app.services.shop_scope import ShopScopeError, resolve_shop_scope_id

TOOLS_LIST_HREF = "/tools"
TOOLS_TITLE = "ابزار و پاکسازی"
TOOLS_ICON = "tools"

SERVICE_CLEANUP = "service_cleanup"
ORDER_CLEANUP = "order_cleanup"
BACKUP = "backup"
HEALTH = "health"
HEALTH_HREF = TOOLS_LIST_HREF + "/health"
RETRIAL = "retrial"
RETRIAL_HREF = TOOLS_LIST_HREF + "/retrial"
CONNECTION_TEST = "connection_test"
CONNECTION_TEST_HREF = "/connection-status"
MAINTENANCE = "maintenance"
MAINTENANCE_HREF = TOOLS_LIST_HREF + "/maintenance"


@dataclass(frozen=True, slots=True)
class ToolSection:
    key: str
    label: str
    href: str
    description: str
    icon: str


_SERVICE_CLEANUP = ToolSection(
    SERVICE_CLEANUP, "پاکسازی سرویس‌ها", "/service-cleanup",
    "حذف خودکار سرویس‌های منقضی و بی‌حجم", "trash",
)
# The cleanup tab of the finance settings modal (finance_pages opens it from ``settings=cleanup``).
_ORDER_CLEANUP = ToolSection(
    ORDER_CLEANUP, "پاکسازی سفارش‌ها", "/finance?tab=orders&settings=cleanup",
    "حذف سفارش‌ها و پرداخت‌های رهاشده", "cart",
)
_HEALTH = ToolSection(
    HEALTH, "سلامت سیستم", HEALTH_HREF,
    "دیتابیس، پنل، ربات، بکاپ و کارهای پس‌زمینه", "pulse",
)
_MAINTENANCE = ToolSection(
    MAINTENANCE, "نگهداری سرور", MAINTENANCE_HREF,
    "ربات‌ها، کش، همگام‌سازی، راه‌اندازی مجدد و تعمیر نصب", "sliders",
)
_CONNECTION_TEST = ToolSection(
    CONNECTION_TEST, "تست اتصال سرویس", CONNECTION_TEST_HREF,
    "پیشرفته و آزمایشی؛ تا خودتان راه‌اندازی نکنید خاموش است", "nodes",
)
_RETRIAL = ToolSection(
    RETRIAL, "ریست کاربران تست", RETRIAL_HREF,
    "تست دوباره برای همه، خریدارها یا کاربران بدون خرید", "trial",
)
_BACKUP = ToolSection(
    BACKUP, "بکاپ / ریستور", "/settings?tab=backup",
    "ساخت بکاپ، ریستور روی همین سرور یا سرور جدید", "download",
)

# (group label, section keys in display order); a group with none of them is left out.
_GROUP_LAYOUT: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("پاکسازی", (SERVICE_CLEANUP, ORDER_CLEANUP)),
    ("کاربران تست", (RETRIAL,)),
    ("نگهداری", (HEALTH, MAINTENANCE, BACKUP)),
    ("پیشرفته", (CONNECTION_TEST,)),
)


def _can_open_service_cleanup(staff: Mapping[str, Any]) -> bool:
    """Same rule as /service-cleanup and its POST routes (``cleanup_scope``)."""
    try:
        cleanup_scope(dict(staff))
    except PermissionError:
        return False
    return True


def _can_open_order_cleanup(staff: Mapping[str, Any]) -> bool:
    """Same rules as the finance page, its settings modal, and the cleanup tab inside it (``purge_scope``)."""
    authz = authz_from_staff(dict(staff))
    is_admin = staff.get("role") == "admin"
    if not (can_shop(authz, "orders") or can_shop(authz, "payments")):
        return False
    if not (is_admin or can_shop(authz, "shop_settings")):
        return False
    try:
        purge_scope(dict(staff))
    except PermissionError:
        return False
    return True


def _can_open_retrial(staff: Mapping[str, Any]) -> bool:
    """The trial users page (``trial_users`` and a shop scope) plus the ``trial_reset`` right its action needs."""
    authz = authz_from_staff(dict(staff))
    if not (can_shop(authz, "trial_users") and can_shop(authz, "trial_reset")):
        return False
    try:
        resolve_shop_scope_id(dict(staff))
    except ShopScopeError:
        return False
    return True


def is_owner_staff(staff: Mapping[str, Any]) -> bool:
    """Same rule as ``require_admin``, which guards the system settings and the health page."""
    return staff.get("role") == "admin" and is_explicit_owner_staff(dict(staff))


def tool_sections(staff: Mapping[str, Any] | None) -> tuple[ToolSection, ...]:
    """Tools the staff member can open, in display order. Empty when unauthenticated."""
    if not staff:
        return ()
    allowed = {
        SERVICE_CLEANUP: _can_open_service_cleanup(staff),
        ORDER_CLEANUP: _can_open_order_cleanup(staff),
        RETRIAL: _can_open_retrial(staff),
        HEALTH: is_owner_staff(staff),
        MAINTENANCE: is_owner_staff(staff),
        BACKUP: is_owner_staff(staff),
        CONNECTION_TEST: is_owner_staff(staff),
    }
    tools = (_SERVICE_CLEANUP, _ORDER_CLEANUP, _RETRIAL, _HEALTH, _MAINTENANCE, _BACKUP, _CONNECTION_TEST)
    by_key = {s.key: s for s in tools}
    return tuple(by_key[key] for _label, keys in _GROUP_LAYOUT for key in keys if allowed[key])


def tools_hub_sections(sections: tuple[ToolSection, ...]) -> tuple[HubSection, ...]:
    """The list page of the area (DESIGN_SYSTEM.md §6-2): one card per group, one row per allowed tool."""
    keys = {s.key for s in sections}
    by_key = {s.key: s for s in sections}
    hub: list[HubSection] = []
    for label, members in _GROUP_LAYOUT:
        rows = tuple(
            HubRow(label=by_key[m].label, href=by_key[m].href, description=by_key[m].description, icon=by_key[m].icon)
            for m in members
            if m in keys
        )
        if rows:
            hub.append(HubSection(label=label, rows=rows))
    return tuple(hub)


def tools_area_nav(sections: tuple[ToolSection, ...], active_href: str) -> SettingsNav:
    """The tools list as the menu beside each tool page on a desktop (DESIGN_SYSTEM.md §6-2)."""
    return area_nav(tools_hub_sections(sections), active_href)


def tools_first_page(sections: tuple[ToolSection, ...]) -> str:
    """The page a desktop opens instead of the tools list: the first tool that is a page of this area's menu.

    The order cleanup row opens a modal of the finance page, which has no tools menu, so it is never opened
    in place of the list.
    """
    return next((s.href for s in sections if s.key != ORDER_CLEANUP), "")
