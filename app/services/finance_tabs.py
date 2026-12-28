"""Which tabs of the «مالی» strip a signed-in staff member may open.

Each tab's rule here is the same rule its route checks, so the strip never offers a link that ends in a
redirect or a 403. The emergency and reservation desks are pages of their own that show this strip, like the
PAYG report. ``trial_users_shop_scope`` is the rule of the trial-users page, which lives under «بازاریابی».
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from app.services.authz import authz_from_staff, can_shop
from app.services.shop_scope import ShopScopeError, is_platform_admin, resolve_shop_scope_id, shop_owner_id

EMERGENCY_PERMISSION = "emergency_service"
RESERVATIONS_PERMISSION = "reservations"
TRIAL_USERS_PERMISSION = "trial_users"


@dataclass(frozen=True, slots=True)
class FinanceTab:
    key: str
    label: str
    href: str


# (the access it needs, the page), in display order.
_ACTION_TABS: tuple[tuple[str, FinanceTab], ...] = (
    ("payments", FinanceTab("waiting", "رسیدها", "/finance?tab=waiting")),
    ("orders", FinanceTab("delivery", "تحویل ناموفق", "/finance?tab=delivery")),
    ("orders", FinanceTab("cancellations", "درخواست لغو", "/finance?tab=cancellations")),
    ("orders", FinanceTab("automation", "تمدید خودکار", "/finance?tab=automation")),
    ("emergency", FinanceTab("emergency", "سرویس اضطراری", "/emergency")),
    ("reservations", FinanceTab("reservations", "رزرو پلن", "/reservations")),
)

# «گزارش» is open to everyone with a finance tab, so a tab the caller may not open falls back to it.
REPORTS_TAB = "reports"
REPORTS_HREF = "/finance?tab=reports"
PAYMENTS_TAB = "payments"
PAYMENT_SETTINGS_HREF = "/finance?tab=orders&settings=payment"
OVERVIEW_PATH = "/dashboard"
WAITING_TAB = "waiting"
# What the sidebar is told while a finance settings page is open: none of the tabs is the current page.
SETTINGS_VIEW = "settings"
_LIST_TABS: tuple[tuple[str, FinanceTab], ...] = (
    ("orders", FinanceTab("orders", "سفارش‌ها", "/finance?tab=orders")),
    ("payments", FinanceTab("payments", "پرداخت‌ها", "/finance?tab=payments")),
)


@dataclass(frozen=True, slots=True)
class FinanceTabAccess:
    orders: bool
    payments: bool
    payg: bool
    emergency: bool
    reservations: bool

    def action_tabs(self) -> tuple[FinanceTab, ...]:
        """The pages under «منتظر» the caller may open: work that waits for a decision."""
        allowed = {"payments": self.payments, "orders": self.orders, "emergency": self.emergency, "reservations": self.reservations}
        return tuple(tab for need, tab in _ACTION_TABS if allowed[need])

    def waiting_href(self, counts: object = None) -> str:
        """Where «منتظر» leads: the first kind with open work, so its number never opens an empty list."""
        tabs = self.action_tabs()
        busy = (tab for tab in tabs if getattr(counts, tab.key, 0))
        return next(busy, tabs[0]).href if tabs else REPORTS_HREF

    def pages(self) -> tuple[FinanceTab, ...]:
        """The pages of «مالی» in display order, for the strip above them and for the sidebar."""
        waiting = self.action_tabs()
        pages = [FinanceTab(WAITING_TAB, "منتظر", waiting[0].href)] if waiting else []
        pages.extend(tab for need, tab in _LIST_TABS if getattr(self, need))
        if self.orders or self.payments:
            pages.append(FinanceTab(REPORTS_TAB, "گزارش", REPORTS_HREF))
        return tuple(pages)


def resolve_finance_tab(requested: str, *, orders: bool, payments: bool) -> str:
    """The tab ``/finance`` opens for ``requested``: itself when the caller may open it, else the nearest one."""
    needs = {tab.key: need for need, tab in (*_ACTION_TABS, *_LIST_TABS) if tab.href.startswith("/finance?")}
    if requested not in needs and requested != REPORTS_TAB:
        requested = WAITING_TAB if payments else REPORTS_TAB
    allowed = {"orders": orders, "payments": payments}
    return requested if allowed.get(needs.get(requested, ""), True) else REPORTS_TAB


# Finance pages on addresses of their own, and the page of the strip each belongs to.
_DESK_PATHS: tuple[tuple[str, str], ...] = (
    ("/finance/payg", REPORTS_TAB), ("/finance/packages", REPORTS_TAB), (OVERVIEW_PATH, REPORTS_TAB), ("/emergency", WAITING_TAB), ("/reservations", WAITING_TAB),
    ("/service-cancellations", WAITING_TAB), ("/deposits", PAYMENTS_TAB), ("/trust", PAYMENTS_TAB),
)


def open_finance_page(path: str, tab: str, access: FinanceTabAccess) -> str:
    """Which of ``FinanceTabAccess.pages`` the address shows; ``""`` for a settings page or an address outside them."""
    for prefix, page in _DESK_PATHS:
        if path.startswith(prefix):
            # Whoever has the deposits but not the payments opens them from «گزارش».
            return REPORTS_TAB if page == PAYMENTS_TAB and not access.payments else page
    if path != "/finance" or tab == SETTINGS_VIEW:
        return ""
    shown = resolve_finance_tab(tab, orders=access.orders, payments=access.payments)
    return WAITING_TAB if shown in {action.key for action in access.action_tabs()} else shown


def _desk_scope(staff: dict, permission: str, denied: str) -> int | None:
    """The desk the caller manages (``None`` = the platform); raises ``PermissionError``."""
    if is_platform_admin(staff):
        return None
    if not can_shop(authz_from_staff(staff), permission):
        raise PermissionError(denied)
    shop_id = shop_owner_id(staff)
    if not shop_id:
        raise PermissionError("محدودهٔ فروشگاه مشخص نیست")
    return int(shop_id)


def emergency_scope(staff: dict) -> int | None:
    """The emergency desk the caller manages (``None`` = the platform); raises ``PermissionError``."""
    return _desk_scope(staff, EMERGENCY_PERMISSION, "دسترسی سرویس اضطراری ندارید")


def reservation_scope(staff: dict) -> int | None:
    """The reservation desk the caller manages (``None`` = the platform); raises ``PermissionError``."""
    return _desk_scope(staff, RESERVATIONS_PERMISSION, "دسترسی رزرو پلن ندارید")


def trial_users_shop_scope(staff: dict, permission: str = TRIAL_USERS_PERMISSION) -> int | None:
    """The shop whose trial takers the caller may handle; raises ``PermissionError``."""
    if not can_shop(authz_from_staff(staff), permission):
        raise PermissionError(permission)
    try:
        return resolve_shop_scope_id(staff)
    except ShopScopeError:
        raise PermissionError(permission) from None


def _allows(scope: Callable[[dict], int | None], staff: dict) -> bool:
    try:
        scope(staff)
    except PermissionError:
        return False
    return True


def can_manage_emergencies(staff: dict) -> bool:
    return _allows(emergency_scope, staff)


def can_manage_reservations(staff: dict) -> bool:
    return _allows(reservation_scope, staff)


def opens_reports(staff: dict) -> bool:
    """Whether the caller has «گزارش» of the finance pages, where the shop overview opens from."""
    authz = authz_from_staff(staff)
    return can_shop(authz, "orders") or can_shop(authz, "payments")


def finance_tab_access(staff: dict) -> FinanceTabAccess:
    authz = authz_from_staff(staff)
    return FinanceTabAccess(
        orders=can_shop(authz, "orders"),
        payments=can_shop(authz, "payments"),
        payg=bool(staff.get("web_owner")),
        emergency=can_manage_emergencies(staff),
        reservations=can_manage_reservations(staff),
    )
