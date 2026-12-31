"""Which marketing & loyalty sections a signed-in staff member may open.

The panel groups the loyalty club, discounts, targeted campaigns and broadcasts under one
navigation entry. Visibility here mirrors the guard of each route exactly, so
the sidebar and the shared tab strip never offer a link that ends in a 403 and
never reveal a section the route would refuse.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from app.services.authz import authz_from_staff, can_shop
from app.services.cashback_rules import cashback_scope
from app.services.discount_rule_admin import discount_rule_scope
from app.services.funnel_access import funnel_shop_scope
from app.services.gift_codes import gift_code_scope
from app.services.loyalty_sections import CLUB_PAGES, REFERRAL, can_edit_referral_text
from app.services.panel_nav import RETRIAL_HREF
from app.services.platform_identity import is_explicit_owner_staff
from app.services.referral_gift_settings import referral_gift_scope
from app.services.settings_hub import HubRow, HubSection
from app.services.shop_scope import ShopScopeError, resolve_shop_scope_id

CLUB = "club"
CLUB_SETTINGS = "club_settings"
CLUB_RULES = "club_rules"
CLUB_REWARDS = "club_rewards"
CLUB_WHEEL = "club_wheel"
CLUB_TIERS = "club_tiers"
CLUB_REFERRAL = "club_referral"
CLUB_TRANSACTIONS = "club_transactions"
REFERRAL_GIFTS = "referral_gifts"
DISCOUNTS = "discounts"
RANDOM_DISCOUNTS = "random_discounts"
GIFT_CODES = "gift_codes"
CASHBACK = "cashback"
DISCOUNT_RULES = "discount_rules"
FUNNEL = "funnel"
CAMPAIGNS = "campaigns"
TRIAL_USERS = "trial_users"
BROADCAST = "broadcast"
SHOP_BROADCAST = "shop_broadcast"
CHANNELS = "channels"
SHOP_CHANNELS = "shop_channels"
PLATFORM_CHANNELS_PATH = "/channels"
SHOP_CHANNELS_PATH = "/shop-channels"


@dataclass(frozen=True, slots=True)
class MarketingSection:
    key: str
    label: str
    href: str


# Every page of the club is a row of its own (``loyalty_sections``); the referral texts need one more permission.
_CLUB_SECTIONS: tuple[MarketingSection, ...] = tuple(
    MarketingSection(page.nav_key, page.label, page.href) for page in CLUB_PAGES if page.tab != REFERRAL
)
_CLUB_REFERRAL_SECTION: tuple[MarketingSection, ...] = tuple(
    MarketingSection(page.nav_key, page.label, page.href) for page in CLUB_PAGES if page.tab == REFERRAL
)
_REFERRAL_GIFTS_SECTION = MarketingSection(REFERRAL_GIFTS, "هدیهٔ دعوت", "/referral-gifts")
_DISCOUNT_SECTION = MarketingSection(DISCOUNTS, "تخفیف‌ها", "/catalog-discounts")
_RANDOM_DISCOUNT_SECTION = MarketingSection(RANDOM_DISCOUNTS, "تخفیف تصادفی", "/random-discounts")
_GIFT_CODE_SECTION = MarketingSection(GIFT_CODES, "کد هدیه", "/gift-codes")
_CASHBACK_SECTION = MarketingSection(CASHBACK, "کش‌بک", "/cashback")
_DISCOUNT_RULES_SECTION = MarketingSection(DISCOUNT_RULES, "تخفیف خودکار", "/discount-rules")
_FUNNEL_SECTION = MarketingSection(FUNNEL, "رفتار کاربر", "/funnel")
_CAMPAIGN_SECTION = MarketingSection(CAMPAIGNS, "کمپین هدفمند", "/campaigns")
_TRIAL_USERS_SECTION = MarketingSection(TRIAL_USERS, "کاربران تست", "/trial-users")
_BROADCAST_SECTION = MarketingSection(BROADCAST, "پیام گروهی", "/broadcast")
_SHOP_BROADCAST_SECTION = MarketingSection(SHOP_BROADCAST, "پیام گروهی", "/shop-broadcast")
_CHANNELS_SECTION = MarketingSection(CHANNELS, "کانال‌ها", PLATFORM_CHANNELS_PATH)
_SHOP_CHANNELS_SECTION = MarketingSection(SHOP_CHANNELS, "کانال‌ها", SHOP_CHANNELS_PATH)


def _has_shop_scope(staff: Mapping[str, Any]) -> bool:
    """Staff without a resolvable shop (broken reseller, PG staff, bare ``role=admin``) get no tenant data."""
    try:
        resolve_shop_scope_id(dict(staff))
    except ShopScopeError:
        return False
    return True


def _can_open_feature(staff: Mapping[str, Any], permission: str) -> bool:
    """Feature permission plus a shop scope, as the loyalty, discount and campaign pages all require."""
    return can_shop(authz_from_staff(staff), permission) and _has_shop_scope(staff)


def _can_open_gift_codes(staff: Mapping[str, Any]) -> bool:
    """Same rule as the gift-code page and its POST routes (``gift_code_scope``)."""
    try:
        gift_code_scope(staff)
    except PermissionError:
        return False
    return True


def _can_open_cashback(staff: Mapping[str, Any]) -> bool:
    """Same rule as the cashback page and its POST routes (``cashback_scope``)."""
    try:
        cashback_scope(staff)
    except PermissionError:
        return False
    return True


def _can_open_referral_gifts(staff: Mapping[str, Any]) -> bool:
    """Same rule as the invite gift page and its POST routes (``referral_gift_scope``)."""
    try:
        referral_gift_scope(staff)
    except PermissionError:
        return False
    return True


def _can_open_discount_rules(staff: Mapping[str, Any]) -> bool:
    """Same rule as the automatic discount page and its POST routes (``discount_rule_scope``)."""
    try:
        discount_rule_scope(staff)
    except PermissionError:
        return False
    return True


def _can_open_funnel(staff: Mapping[str, Any]) -> bool:
    """Same rule as the funnel page (``funnel_shop_scope``)."""
    try:
        funnel_shop_scope(staff)
    except PermissionError:
        return False
    return True


def _can_open_club_referral(staff: Mapping[str, Any]) -> bool:
    """Same rule as the club's referral page: ``loyalty`` plus the right to edit the referral texts."""
    return _can_open_feature(staff, "loyalty") and can_edit_referral_text(staff)


def _can_open_broadcast(staff: Mapping[str, Any]) -> bool:
    """Same rule as ``require_admin``: ``role=admin`` plus an explicit Owner principal."""
    return staff.get("role") == "admin" and is_explicit_owner_staff(dict(staff))


def _can_open_shop_broadcast(staff: Mapping[str, Any]) -> bool:
    """Same rule as ``shop_broadcast_scope``: ``broadcast`` plus a concrete shop id."""
    if not can_shop(authz_from_staff(staff), "broadcast"):
        return False
    try:
        return resolve_shop_scope_id(dict(staff)) is not None
    except ShopScopeError:
        return False


def can_open_shop_channels(staff: Mapping[str, Any] | None) -> bool:
    """Same rule as the shop channel pages: ``channel_posts`` plus a concrete shop id."""
    if not staff or not can_shop(authz_from_staff(staff), "channel_posts"):
        return False
    try:
        return resolve_shop_scope_id(dict(staff)) is not None
    except ShopScopeError:
        return False


def channels_page(staff: Mapping[str, Any] | None) -> str | None:
    """The channel page this staff member may open (the platform's or their shop's), or None."""
    if not staff:
        return None
    if _can_open_broadcast(staff):
        return _CHANNELS_SECTION.href
    return _SHOP_CHANNELS_SECTION.href if can_open_shop_channels(staff) else None


def group_message_page(staff: Mapping[str, Any] | None) -> str | None:
    """The group-message page this staff member may open (the platform or their shop), or None."""
    if not staff:
        return None
    if _can_open_broadcast(staff):
        return _BROADCAST_SECTION.href
    return _SHOP_BROADCAST_SECTION.href if _can_open_shop_broadcast(staff) else None


def can_open_campaigns(staff: Mapping[str, Any] | None) -> bool:
    """Same rule as the campaigns page, which now opens from the group-message page."""
    return bool(staff) and _can_open_feature(staff, "campaigns")


def _feature_rule(permission: str) -> Callable[[Mapping[str, Any]], bool]:
    return lambda staff: _can_open_feature(staff, permission)


# (who may open it, the sections it adds), in display order.
_SECTION_RULES: tuple[tuple[Callable[[Mapping[str, Any]], bool], tuple[MarketingSection, ...]], ...] = (
    (_feature_rule("loyalty"), _CLUB_SECTIONS),
    (_can_open_club_referral, _CLUB_REFERRAL_SECTION),
    (_can_open_referral_gifts, (_REFERRAL_GIFTS_SECTION,)),
    (_can_open_cashback, (_CASHBACK_SECTION,)),
    (_feature_rule("catalog_discounts"), (_DISCOUNT_SECTION,)),
    (_can_open_discount_rules, (_DISCOUNT_RULES_SECTION,)),
    (_can_open_gift_codes, (_GIFT_CODE_SECTION,)),
    (_feature_rule("random_discounts"), (_RANDOM_DISCOUNT_SECTION,)),
    (_feature_rule("campaigns"), (_CAMPAIGN_SECTION,)),
    (_feature_rule("trial_users"), (_TRIAL_USERS_SECTION,)),
    (_can_open_funnel, (_FUNNEL_SECTION,)),
    (_can_open_shop_broadcast, (_SHOP_BROADCAST_SECTION,)),
    (_can_open_broadcast, (_BROADCAST_SECTION,)),
    (can_open_shop_channels, (_SHOP_CHANNELS_SECTION,)),
    (_can_open_broadcast, (_CHANNELS_SECTION,)),
)


def marketing_sections(staff: Mapping[str, Any] | None) -> tuple[MarketingSection, ...]:
    """Sections the staff member can open, in display order. Empty when unauthenticated."""
    if not staff:
        return ()
    return tuple(section for allowed, sections in _SECTION_RULES if allowed(staff) for section in sections)


@dataclass(frozen=True, slots=True)
class MarketingGroup:
    """One entry of the marketing tab strip; sections of the same topic open as sub-tabs."""

    key: str
    label: str
    sections: tuple[MarketingSection, ...]

    @property
    def href(self) -> str:
        return self.sections[0].href


# (group key, label, section keys in display order). Group messages are not listed: they have their own sidebar entry
# (panel_nav.BROADCAST_KEY), and campaigns open from the group-message page for staff who may open it.
_GROUP_LAYOUT: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    # Rewards first: every page of the club, the invite gifts beside the referral texts, cashback, then the points
    # ledger; offers from the most used.
    ("club", "باشگاه مشتریان", (
        CLUB, CLUB_SETTINGS, CLUB_RULES, CLUB_REWARDS, CLUB_WHEEL, CLUB_TIERS, CLUB_REFERRAL, REFERRAL_GIFTS,
        CASHBACK, CLUB_TRANSACTIONS,
    )),
    ("offers", "تخفیف و کد هدیه", (DISCOUNTS, DISCOUNT_RULES, GIFT_CODES, RANDOM_DISCOUNTS)),
    ("campaigns", "کمپین‌ها", (CAMPAIGNS,)),
    ("trials", "کاربران تست", (TRIAL_USERS,)),
    ("funnel", "رفتار کاربر", (FUNNEL,)),
    ("channels", "کانال‌ها", (CHANNELS, SHOP_CHANNELS)),
)


def marketing_groups(sections: tuple[MarketingSection, ...]) -> tuple[MarketingGroup, ...]:
    """Group the sections a staff member may open; a group with none of them is left out."""
    by_key = {s.key: s for s in sections}
    if BROADCAST in by_key or SHOP_BROADCAST in by_key:
        # Campaigns open from the group-message page instead.
        by_key.pop(CAMPAIGNS, None)
    groups = []
    for key, label, members in _GROUP_LAYOUT:
        allowed = tuple(by_key[m] for m in members if m in by_key)
        if allowed:
            groups.append(MarketingGroup(key, label, allowed))
    return tuple(groups)


# The marketing area as a list (DESIGN_SYSTEM.md §6-2): one card per group, one row per section the staff member may
# open. The sidebar entry opens this list (panel_nav.MARKETING_LIST_HREF); every section page leads back to it.
SECTION_DESCRIPTIONS: dict[str, str] = {
    **{page.nav_key: page.description for page in CLUB_PAGES},
    REFERRAL_GIFTS: "حجم، روز یا سرویس هدیه برای دعوت دوستان",
    DISCOUNTS: "تخفیف درصدی یا مبلغی روی پلن‌ها",
    DISCOUNT_RULES: "اولین خرید، مشتری قبلی، برگشتی و تمدید زودهنگام",
    RANDOM_DISCOUNTS: "مبلغ نهایی متفاوت برای هر سفارش",
    GIFT_CODES: "کد شارژ کیف پول یا تخفیف برای کاربران",
    CASHBACK: "پول، حجم، روز یا سرویس هدیه بعد از خرید",
    CAMPAIGNS: "پیام هدفمند به گروهی از کاربران",
    BROADCAST: "پیام همگانی به کاربران ربات",
    SHOP_BROADCAST: "پیام همگانی به کاربران فروشگاه",
    CHANNELS: "پست با دکمه در کانال و دکمه زیر پست‌های کانال",
    SHOP_CHANNELS: "پست با دکمه در کانال و دکمه زیر پست‌های کانال",
    TRIAL_USERS: "اکانت تست و محدودیت‌های آن",
    FUNNEL: "از ورود به ربات تا خرید، مرحله به مرحله",
}
SECTION_ICONS: dict[str, str] = {
    **{page.nav_key: page.icon for page in CLUB_PAGES},
    REFERRAL_GIFTS: "gift",
    DISCOUNTS: "discounts",
    DISCOUNT_RULES: "discounts",
    RANDOM_DISCOUNTS: "discounts",
    GIFT_CODES: "gift",
    CASHBACK: "wallet",
    CAMPAIGNS: "megaphone",
    BROADCAST: "megaphone",
    SHOP_BROADCAST: "megaphone",
    CHANNELS: "telegram",
    SHOP_CHANNELS: "telegram",
    TRIAL_USERS: "trial",
    FUNNEL: "sales",
}


@dataclass(frozen=True, slots=True)
class MergedRow:
    """Several pages of one subject: one row in the list, and a tab strip on each of the pages.

    The pages keep their own addresses, permissions, forms and rules; ``tabs`` names each inside the strip.
    """

    label: str
    description: str
    icon: str
    tabs: tuple[tuple[str, str], ...]


_MERGED_ROWS: tuple[MergedRow, ...] = (
    MergedRow("دعوت دوستان", "پاداش امتیازی معرف، هدیهٔ دو طرف و متن پیام دعوت", "users-pair",
              ((CLUB_REFERRAL, "پاداش و متن"), (REFERRAL_GIFTS, "هدیهٔ دعوت"))),
    MergedRow("تخفیف‌ها", "تخفیف پلن‌ها، تخفیف خودکار و تصادفی، و کد هدیه", "discounts",
              ((DISCOUNTS, "پلن‌ها"), (DISCOUNT_RULES, "خودکار"), (RANDOM_DISCOUNTS, "تصادفی"),
               (GIFT_CODES, "کد هدیه"))),
)


@dataclass(frozen=True, slots=True)
class MarketingTab:
    label: str
    href: str
    is_active: bool


def _merged_tabs(row: MergedRow, sections: tuple[MarketingSection, ...]) -> tuple[tuple[str, MarketingSection], ...]:
    """The pages of ``row`` the viewer may open; fewer than two are not worth a strip and stay ordinary rows."""
    by_key = {section.key: section for section in sections}
    held = tuple((label, by_key[key]) for key, label in row.tabs if key in by_key)
    return held if len(held) > 1 else ()


def marketing_tabs(sections: tuple[MarketingSection, ...], active_href: str) -> tuple[MarketingTab, ...]:
    """The strip above a page that shares its list row with others; empty for a page with a row of its own."""
    for row in _MERGED_ROWS:
        held = _merged_tabs(row, sections)
        if any(section.href == active_href for _label, section in held):
            return tuple(MarketingTab(label, section.href, section.href == active_href) for label, section in held)
    return ()


def _list_href(sections: tuple[MarketingSection, ...], href: str) -> str:
    """The list row of the page at ``href``: its own, or the first page of the row it shares."""
    tabs = marketing_tabs(sections, href)
    return tabs[0].href if tabs else href


def _hub_rows(group: MarketingGroup, sections: tuple[MarketingSection, ...]) -> tuple[HubRow, ...]:
    merged = {section.key: row for row in _MERGED_ROWS for _label, section in _merged_tabs(row, sections)}
    rows: list[HubRow] = []
    shown: set[str] = set()
    for section in group.sections:
        row = merged.get(section.key)
        if row is None:
            rows.append(HubRow(label=section.label, href=section.href,
                               description=SECTION_DESCRIPTIONS.get(section.key, ""),
                               icon=SECTION_ICONS.get(section.key, "megaphone")))
        elif row.label not in shown:
            shown.add(row.label)
            rows.append(HubRow(label=row.label, href=_list_href(sections, section.href),
                               description=row.description, icon=row.icon))
    return tuple(rows)


def marketing_hub_sections(sections: tuple[MarketingSection, ...]) -> tuple[HubSection, ...]:
    """The list of the marketing area for the sections ``marketing_sections`` allowed."""
    return tuple(
        HubSection(label=group.label, rows=_hub_rows(group, sections)) for group in marketing_groups(sections)
    )


# «فروشگاه» shows the same sections by what the owner wants to do. The club has many pages, so it is one row there
# and its pages are the list at ``CLUB_LIST_HREF``.
CLUB_TITLE = "باشگاه مشتریان"
CLUB_LIST_HREF = "/marketing"
_CLUB_LIST_KEYS: tuple[str, ...] = (
    CLUB, CLUB_SETTINGS, CLUB_RULES, CLUB_REWARDS, CLUB_WHEEL, CLUB_TIERS, CLUB_TRANSACTIONS,
)
_STORE_LAYOUT: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("offers", "پیام و تخفیف", (
        BROADCAST, SHOP_BROADCAST, CAMPAIGNS, DISCOUNTS, DISCOUNT_RULES, GIFT_CODES, RANDOM_DISCOUNTS, CHANNELS,
        SHOP_CHANNELS,
    )),
    ("gifts", "هدیه‌های خودکار", (CLUB, CLUB_REFERRAL, REFERRAL_GIFTS, CASHBACK)),
    ("reports", "رفتار مشتری", (TRIAL_USERS, FUNNEL)),
)


def _club_row() -> HubRow:
    return HubRow(CLUB_TITLE, CLUB_LIST_HREF, "امتیاز خرید، جایزه، سطح و چرخ شانس", "loyalty")


def marketing_store_sections(sections: tuple[MarketingSection, ...]) -> tuple[HubSection, ...]:
    """The marketing rows of the «فروشگاه» list; the club is one row that opens its own list."""
    by_key = {s.key: s for s in sections}
    if BROADCAST in by_key or SHOP_BROADCAST in by_key:
        by_key.pop(CAMPAIGNS, None)
    hub: list[HubSection] = []
    for key, label, members in _STORE_LAYOUT:
        held = tuple(by_key[m] for m in members if m in by_key)
        if not held:
            continue
        rows = _hub_rows(MarketingGroup(key, label, held), sections)
        if CLUB in by_key and key == "gifts":
            rows = (_club_row(), *(row for row in rows if row.href != by_key[CLUB].href))
        hub.append(HubSection(label=label, rows=rows))
    return tuple(hub)


def store_row_href(sections: tuple[MarketingSection, ...], path: str, tab: str = "") -> str:
    """The «فروشگاه» row that leads to the marketing page at ``path``; ``""`` when no row does."""
    if path.startswith(RETRIAL_HREF):
        return next((s.href for s in sections if s.key == TRIAL_USERS), "")
    if path.startswith("/campaigns"):
        messages = next((s.href for s in sections if s.key in (BROADCAST, SHOP_BROADCAST)), "")
        return messages or next((s.href for s in sections if s.key == CAMPAIGNS), "")
    on_path = [s for s in sections if path == s.href.split("?")[0] or path.startswith(s.href.split("?")[0] + "/")]
    if not on_path:
        return CLUB_LIST_HREF if path == CLUB_LIST_HREF else ""
    page = next((s for s in on_path if s.href.endswith(f"?tab={tab}")), on_path[0])
    return CLUB_LIST_HREF if page.key in _CLUB_LIST_KEYS else _list_href(sections, page.href)


def club_list_sections(sections: tuple[MarketingSection, ...]) -> tuple[HubSection, ...]:
    """The pages of the club as a list; empty for someone who may not open the club."""
    held = tuple(s for key in _CLUB_LIST_KEYS for s in sections if s.key == key)
    return (HubSection(CLUB_TITLE, _hub_rows(MarketingGroup(CLUB, CLUB_TITLE, held), sections)),) if held else ()
