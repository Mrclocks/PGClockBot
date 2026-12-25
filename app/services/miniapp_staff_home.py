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
from app.services.home_shortcuts import MINIAPP_HOME, load_home_shortcuts
from app.services.miniapp_shortcuts import shortcut_items
from app.services.miniapp_staff import MiniStaff, StaffDenied
from app.services.miniapp_staff_actor import desk_staff
from app.services.nav_work_counts import NO_WORK, WorkCounts, work_counts_for
from app.services.representative_rights import attach_family_rights, staff_may_manage_children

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


# What a page of «فروشگاه» leaves to the web panel, offered at its end.
STORE_PAGES: tuple[WebPage, ...] = (
    WebPage("plans", "ساخت پلن از صفر", "/plans#modal-plan-unified", "/plans#modal-plan-unified", "plans"),
    WebPage("gift_codes", "کد با شرط و حذف کد", "/gift-codes", "/gift-codes", "gift_codes"),
    WebPage("broadcast", "پیام با عکس، دکمه یا زمان", "/broadcast#modal-bc-new", "/shop-broadcast#modal-bc-new", "broadcast"),
    WebPage("nodes", "مدیریت نودها", "/pg/nodes", ""),
)
SETTINGS_PAGES: tuple[WebPage, ...] = (
    WebPage("payment", "درگاه و کارت بانکی", PAYMENT_SETTINGS_HREF, PAYMENT_SETTINGS_HREF, "shop_settings"),
    WebPage("texts", "متن‌ها و منوی ربات", "/settings", "/shop-settings", "shop_settings"),
    WebPage("resellers", "دسترسی نمایندگان", "/resellers", ""),
    WebPage("backup", "بکاپ و آپدیت", "/settings?tab=backup", ""),
)
_AREAS = {"store": STORE_PAGES, "settings": SETTINGS_PAGES}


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


def staff_rights(staff: MiniStaff) -> dict[str, bool]:
    """Which lists this person may open here; every list checks its own permission again."""
    return {
        "customers": staff.can("dashboard"), "orders": staff.can("orders"), "payments": staff.can("payments"),
        "report": staff.can("orders") or staff.can("payments"), "resellers": staff.is_admin,
    }


async def _office(session: AsyncSession, staff: MiniStaff) -> dict[str, Any]:
    """The chosen shortcuts and whether this person has sub-representatives; a closed shop has neither."""
    try:
        record = await desk_staff(session, staff)
    except StaffDenied:
        return {"shortcuts": [], "has_children": False}
    chosen = (await load_home_shortcuts(session, record, MINIAPP_HOME)).chosen
    return {
        "shortcuts": shortcut_items(chosen),
        "has_children": staff.shop_id is not None and staff_may_manage_children(await attach_family_rights(session, record)),
    }


async def staff_desk_payload(session: AsyncSession, staff: MiniStaff, *, has_panel: bool) -> dict[str, Any]:
    """The waiting work, the week's sales and, while the panel has an address, the web pages beside them."""
    counts = await staff_work_counts(session, staff)
    trend = await sales_trend_or_empty(session, reseller_id=staff.shop_id)
    return {
        **await _office(session, staff),
        "work": work_rows(counts),
        "rights": staff_rights(staff),
        "trend": [{"weekday": day["weekday"], "revenue": int(day["revenue"])} for day in trend["days"]],
        "pages": web_pages(staff) if has_panel else {},
    }
