"""The staff side of the Mini App: its five tabs, the work that waits and the pages that open in the web panel.

The tabs are the panel's own areas under the same names. The numbers beside them, and the rows of «منتظر شما», are the
counts of the panel's menu (``nav_work_counts``), so the two places never disagree.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.action_center import MONEY_WORK
from app.services.dashboard_trend import sales_trend_or_empty
from app.services.db_safe import rollback_quiet
from app.services.finance_tabs import PAYMENT_SETTINGS_HREF
from app.services.miniapp_staff import MiniStaff
from app.services.nav_work_counts import NO_WORK, WorkCounts, work_counts_for

logger = logging.getLogger(__name__)

_TICKETS_WORK = ("tickets", "تیکت باز", "پشتیبانی کاربران", "/tickets", "warn")
# ``WorkCounts`` names the receipts by their finance tab; the action center names them «pending».
_COUNT_OF = {"pending": "waiting"}


@dataclass(frozen=True, slots=True)
class WebPage:
    """A page of the web panel the Mini App links to; ``permission`` "" is open to every staff member."""

    key: str
    label: str
    admin_path: str
    shop_path: str
    permission: str = ""


STORE_PAGES: tuple[WebPage, ...] = (
    WebPage("plans", "پلن‌ها", "/plans", "/plans", "plans"),
    WebPage("discounts", "تخفیف‌ها", "/catalog-discounts", "/catalog-discounts", "catalog_discounts"),
    WebPage("gift_codes", "کد هدیه", "/gift-codes", "/gift-codes", "gift_codes"),
    WebPage("broadcast", "پیام گروهی", "/broadcast", "/shop-broadcast", "broadcast"),
    WebPage("nodes", "وضعیت اتصال", "/pg/nodes", ""),
)
SETTINGS_PAGES: tuple[WebPage, ...] = (
    WebPage("payment", "درگاه و کارت بانکی", PAYMENT_SETTINGS_HREF, PAYMENT_SETTINGS_HREF, "shop_settings"),
    WebPage("texts", "متن‌ها و منوی ربات", "/settings", "/shop-settings", "shop_settings"),
    WebPage("resellers", "دسترسی نمایندگان", "/resellers", ""),
    WebPage("backup", "بکاپ و آپدیت", "/settings?tab=backup", ""),
)
CUSTOMER_PAGES: tuple[WebPage, ...] = (
    WebPage("users", "کاربران", "/users", "/users", "dashboard"),
    WebPage("resellers", "نمایندگان", "/resellers", ""),
)
FINANCE_PAGES: tuple[WebPage, ...] = (
    WebPage("orders", "سفارش‌ها", "/finance?tab=orders", "/finance?tab=orders", "orders"),
    WebPage("payments", "پرداخت‌ها", "/finance?tab=payments", "/finance?tab=payments", "payments"),
)
_AREAS = {"customers": CUSTOMER_PAGES, "finance": FINANCE_PAGES, "store": STORE_PAGES, "settings": SETTINGS_PAGES}


def web_pages(staff: MiniStaff) -> dict[str, list[dict[str, str]]]:
    """Area to the web panel pages this person may open from it."""
    def path(page: WebPage) -> str:
        if page.permission and not staff.can(page.permission):
            return ""
        return page.admin_path if staff.is_admin else page.shop_path

    return {
        area: [{"id": page.key, "label": page.label, "path": path(page)} for page in pages if path(page)]
        for area, pages in _AREAS.items()
    }


async def staff_work_counts(session: AsyncSession, staff: MiniStaff) -> WorkCounts:
    """Open work this person may handle; a failed count shows no number rather than failing the launch."""
    try:
        return await work_counts_for(session, staff.shop_id, staff.authz)
    except SQLAlchemyError:
        await rollback_quiet(session)
        logger.warning("mini app staff counts failed shop=%s", staff.shop_id, exc_info=True)
        return NO_WORK


def staff_nav(staff: MiniStaff, counts: WorkCounts = NO_WORK) -> list[dict[str, Any]]:
    """The panel's areas as tabs; an area the person may open nothing in is left out."""
    tabs = (
        ("home", "خانه", "home", True, 0),
        ("customers", "مشتری‌ها", "users", staff.can("dashboard") or staff.can("tickets"), counts.tickets),
        ("finance", "مالی", "coins", staff.can("payments") or staff.can("orders"), counts.finance),
        ("store", "فروشگاه", "shop", True, 0),
        ("settings", "تنظیمات", "gear", True, 0),
    )
    return [{"id": key, "label": label, "icon": icon, "badge": count} for key, label, icon, shown, count in tabs if shown]


def work_rows(counts: WorkCounts) -> list[dict[str, Any]]:
    """What waits for this person, in the action center's words and order; nothing waiting, no row."""
    rows = []
    for key, words, detail, path, tone in (*MONEY_WORK, _TICKETS_WORK):
        count = int(getattr(counts, _COUNT_OF.get(key, key)))
        if count:
            rows.append({"key": key, "count": count, "title": words, "detail": detail, "path": path, "tone": tone})
    return rows


async def staff_desk_payload(session: AsyncSession, staff: MiniStaff, *, has_panel: bool) -> dict[str, Any]:
    """The waiting work, the week's sales and, while the panel has an address, the web pages beside them."""
    counts = await staff_work_counts(session, staff)
    trend = await sales_trend_or_empty(session, reseller_id=staff.shop_id)
    return {
        "work": work_rows(counts),
        "trend": [{"weekday": day["weekday"], "revenue": int(day["revenue"])} for day in trend["days"]],
        "pages": web_pages(staff) if has_panel else {},
    }
