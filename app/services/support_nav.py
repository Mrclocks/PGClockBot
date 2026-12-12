"""The «پشتیبانی» area of the web panel: its two tabs, tickets and outage reports, and who sees each.

Both pages carry the same header and tab strip; a staff member who may open only one of them gets
that page without a strip. The sidebar «پشتیبانی» item leads to the first tab the person may open.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.services.authz import authz_from_staff, can_shop
from app.services.panel_tickets import can_access_panel_tickets
from app.services.shop_scope import is_platform_admin

SUPPORT_TITLE = "پشتیبانی"
TICKETS_PAGE = "/tickets"
OUTAGE_PAGE = "/outage-reports"
OUTAGE_PERMISSION = "outage_reports"


@dataclass(frozen=True, slots=True)
class SupportTabs:
    """Which «پشتیبانی» tabs the signed-in staff member may open."""

    tickets: bool
    outage: bool

    @property
    def has_strip(self) -> bool:
        """The strip only appears when it offers a choice."""
        return self.tickets and self.outage


def can_open_ticket_tab(staff: Mapping[str, Any]) -> bool:
    """The same rule as the sidebar's «پشتیبانی»: the owner, PasarGuard staff, or a shop's ``tickets`` right."""
    if not can_access_panel_tickets(dict(staff)):
        return False
    return is_platform_admin(dict(staff)) or staff.get("role") == "pg_staff" or "tickets" in (staff.get("permissions") or ())


def can_open_outage_reports(staff: Mapping[str, Any]) -> bool:
    return is_platform_admin(dict(staff)) or can_shop(authz_from_staff(dict(staff)), OUTAGE_PERMISSION)


def support_tabs(staff: Mapping[str, Any] | None) -> SupportTabs:
    staff = dict(staff or {})
    return SupportTabs(tickets=can_open_ticket_tab(staff), outage=can_open_outage_reports(staff))
