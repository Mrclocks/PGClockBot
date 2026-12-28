"""The customer club's pages in the web panel: one page per part, each a row under «باشگاه مشتریان».

The marketing list (``marketing_nav``) shows these rows and ``/loyalty?tab=<key>`` opens each page, so the club
has one list instead of a page whose settings hid behind a second list in a modal. The referral texts page is
only for staff who may edit those settings, the same rule the settings form they post to applies.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

OVERVIEW = "overview"
SETTINGS = "settings"
RULES = "rules"
REWARDS = "rewards"
WHEEL = "wheel"
WHEEL_SETTINGS = "wheel-settings"
TIERS = "tiers"
REFERRAL = "referral"
TRANSACTIONS = "transactions"

LOYALTY_PATH = "/loyalty"


@dataclass(frozen=True, slots=True)
class ClubPage:
    """One page of the club: its ``tab`` in the URL, its row in the marketing list and its page title."""

    tab: str
    nav_key: str
    label: str
    title: str
    description: str
    icon: str

    @property
    def href(self) -> str:
        return f"{LOYALTY_PATH}?tab={self.tab}"


# Display order: what the club looks like, turning it on, how points are earned and spent, then the ledger.
CLUB_PAGES: tuple[ClubPage, ...] = (
    ClubPage(OVERVIEW, "club", "نمای کلی", "باشگاه مشتریان", "آمار امتیاز، دعوت‌ها و برترین معرف‌ها", "loyalty"),
    ClubPage(SETTINGS, "club_settings", "تنظیمات باشگاه", "تنظیمات باشگاه",
             "روشن بودن باشگاه، ارزش امتیاز و ترتیب دکمه‌های باشگاه در ربات", "settings"),
    ClubPage(RULES, "club_rules", "قوانین امتیاز", "قوانین امتیاز", "کارهایی که امتیاز می‌دهند", "queue"),
    ClubPage(REWARDS, "club_rewards", "جوایز", "جوایز باشگاه", "جوایزی که با امتیاز گرفته می‌شوند", "gift"),
    ClubPage(WHEEL, "club_wheel", "چرخ شانس", "چرخ شانس", "هزینه و سقف چرخش، جایزه‌ها و شانس هر خانه", "refresh"),
    ClubPage(TIERS, "club_tiers", "سطوح", "سطوح مشتری", "سطح‌های مشتری و امتیاز لازم برای هر سطح", "sales"),
    ClubPage(REFERRAL, "club_referral", "پاداش و متن دعوت", "پاداش و متن دعوت",
             "پاداش معرف بعد از خرید دعوت‌شده و متن پیام دعوت", "users-pair"),
    ClubPage(TRANSACTIONS, "club_transactions", "تراکنش‌ها", "تراکنش‌های امتیاز",
             "تعدیل دستی و آخرین تراکنش‌های امتیاز", "receipt"),
)
# A page under one of the club's pages: it has no row of its own in the marketing list.
WHEEL_SETTINGS_PAGE = ClubPage(WHEEL_SETTINGS, "club_wheel", "تنظیمات چرخ", "تنظیمات چرخ", "", "settings")
CLUB_PAGE_BY_TAB: dict[str, ClubPage] = {page.tab: page for page in (*CLUB_PAGES, WHEEL_SETTINGS_PAGE)}

# ``?settings=…`` opened the old settings modal; each value now has its own page.
_LEGACY_SETTINGS = {"1": SETTINGS, "true": SETTINGS, "yes": SETTINGS, "club": SETTINGS, RULES: RULES,
                    REWARDS: REWARDS, WHEEL: WHEEL, TIERS: TIERS, REFERRAL: REFERRAL}


def can_edit_referral_text(staff: Mapping[str, Any]) -> bool:
    """The Owner panel or a shop role with ``shop_settings``: the referral texts are saved through those forms."""
    return staff.get("role") == "admin" or "shop_settings" in (staff.get("permissions") or [])


def club_pages_for(staff: Mapping[str, Any]) -> tuple[ClubPage, ...]:
    """The club pages this staff member may open, in display order (they already hold ``loyalty``)."""
    referral = can_edit_referral_text(staff)
    return tuple(page for page in CLUB_PAGES if page.tab != REFERRAL or referral)


def club_page(tab: str | None, staff: Mapping[str, Any]) -> ClubPage:
    """The page for ``tab``; an unknown tab or one this staff member may not open is the overview."""
    allowed = {page.tab: page for page in (*club_pages_for(staff), WHEEL_SETTINGS_PAGE)}
    return allowed.get(str(tab or "").strip(), CLUB_PAGE_BY_TAB[OVERVIEW])


def legacy_club_href(settings: str | None) -> str | None:
    """Where an old settings-modal link (``?settings=wheel``) belongs now; None for a link that is current."""
    wanted = _LEGACY_SETTINGS.get(str(settings or "").strip())
    return CLUB_PAGE_BY_TAB[wanted].href if wanted is not None else None
