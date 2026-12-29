"""The shortcuts of the home page («میان‌بر»): each staff member picks what they use most, up to ``MAX_SHORTCUTS``.

A choice is stored per person as page keys in their order. What a person may open is decided on every read, so a
permission that was taken away removes its tile without touching the stored choice.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PanelHomeShortcuts
from app.services.authz import authz_from_staff, can_shop
from app.services.deposit_ledger import PERMISSION as DEPOSITS_PERMISSION
from app.services.finance_tabs import PAYMENT_SETTINGS_HREF, REPORTS_HREF
from app.services.identity_chrome import hierarchy_identity
from app.services.inbox_dismissals import staff_dismiss_key
from app.services.marketing_nav import (
    BROADCAST,
    CAMPAIGNS,
    CHANNELS,
    CLUB,
    CLUB_LIST_HREF,
    CLUB_TITLE,
    DISCOUNTS,
    GIFT_CODES,
    SHOP_BROADCAST,
    SHOP_CHANNELS,
    TRIAL_USERS,
    marketing_sections,
)
from app.services.nav_areas import SUBSCRIPTIONS, panel_nav
from app.services.pg_access import staff_user_actions
from app.services.platform_identity import is_explicit_owner_staff

MAX_SHORTCUTS = 8
STAFF_KEY_MAX = 128
# A row of tiles holds four; five or six stand in rows of three, so no row is left with one tile.
MAX_COLUMNS = 4
_COLUMNS_FOR = {5: 3, 6: 3}
DEFAULT_KEYS = ("sale", "user", "plan", "broadcast")
UNKNOWN_SHORTCUT = "یکی از میان‌برها در دسترس شما نیست؛ صفحه را تازه کنید."
TOO_MANY = "حداکثر ۸ میان‌بر می‌توانید روشن کنید."


@dataclass(frozen=True, slots=True)
class Shortcut:
    key: str
    label: str
    href: str
    icon: str


@dataclass(frozen=True, slots=True)
class HomeShortcuts:
    """The tiles in the person's order, and everything else they could turn on."""

    chosen: tuple[Shortcut, ...]
    others: tuple[Shortcut, ...]
    # Every shortcut the person may open, in its own place: a row that is turned off goes back there.
    offered: tuple[Shortcut, ...] = ()
    # What «پیش‌فرض» turns on: the first choice of this home, as far as the person may open it.
    default_keys: tuple[str, ...] = ()

    @property
    def limit(self) -> int:
        return MAX_SHORTCUTS

    @property
    def columns(self) -> int:
        count = len(self.chosen)
        return _COLUMNS_FOR.get(count, max(1, min(count, MAX_COLUMNS)))


@dataclass(frozen=True, slots=True)
class _Reach:
    """What one person may open: the pages of their menu, the marketing pages and their rights."""

    staff: dict[str, Any]
    pages: Mapping[str, str]
    marketing: Mapping[str, str]
    is_owner: bool

    def shop(self, permission: str) -> bool:
        return self.staff.get("role") in ("admin", "reseller") and can_shop(authz_from_staff(self.staff), permission)

    def first(self, *keys: str) -> str:
        """The page of the first key the person holds; one address may have another key for the owner than for a shop."""
        return next((self.pages[key] for key in keys if key in self.pages), "")

    def market(self, *keys: str) -> str:
        return next((self.marketing[key] for key in keys if key in self.marketing), "")


_Offer = tuple[Any, Shortcut]


def _new_work(reach: _Reach) -> tuple[_Offer, ...]:
    """Shortcuts that open the window of something new."""
    broadcast = reach.market(BROADCAST, SHOP_BROADCAST)
    may_create = SUBSCRIPTIONS in reach.pages and staff_user_actions(reach.staff)["create"]
    return (
        (reach.shop(DEPOSITS_PERMISSION), Shortcut("sale", "فروش دستی", "/deposits/new", "coins")),
        (reach.first("users", "customers"), Shortcut("user", "کاربر جدید", "/users#modal-user-create", "users")),
        (may_create, Shortcut("pg_user_new", "اشتراک جدید", "/pg/users#modal-pg-user-create", "phone")),
        ("plans" in reach.pages, Shortcut("plan", "پلن جدید", "/plans#modal-plan-unified", "plans")),
        (broadcast, Shortcut("broadcast", "پیام گروهی", f"{broadcast}#modal-bc-new", "megaphone")),
        (GIFT_CODES in reach.marketing, Shortcut("gift_code", "کد هدیه", "/gift-codes#modal-gift-new", "gift")),
        (DISCOUNTS in reach.marketing,
         Shortcut("discount", "تخفیف جدید", "/catalog-discounts#modal-discount-new", "discounts")),
    )


def _daily_work(reach: _Reach) -> tuple[_Offer, ...]:
    """Lists people come back to during the day."""
    subscriptions = "اشتراک‌ها" if "customers" in reach.pages else "کاربران پاسارگارد"
    representatives = "نمایندگان" if "resellers" in reach.pages else "زیرمجموعه‌ها"
    return (
        ("inbox" in reach.pages, Shortcut("inbox", "مرکز اقدام", "/inbox", "inbox")),
        (reach.shop("payments"), Shortcut("receipts", "رسیدها", "/finance?tab=waiting", "receipt")),
        ("tickets" in reach.pages, Shortcut("tickets", "پشتیبانی", "/tickets", "ticket")),
        (reach.shop("orders"), Shortcut("orders", "سفارش‌ها", "/finance?tab=orders", "cart")),
        ("finance" in reach.pages, Shortcut("reports", "گزارش مالی", REPORTS_HREF, "sales")),
        (SUBSCRIPTIONS in reach.pages, Shortcut("pg_users", subscriptions, "/pg/users", "user")),
        (reach.first("resellers", "my_resellers"),
         Shortcut("resellers", representatives, "/resellers", "resellers")),
        (TRIAL_USERS in reach.marketing, Shortcut("trial_users", "کاربران تست", "/trial-users", "trial")),
        (CAMPAIGNS in reach.marketing, Shortcut("campaigns", "کمپین‌ها", "/campaigns", "spark")),
        (CLUB in reach.marketing, Shortcut("club", CLUB_TITLE, CLUB_LIST_HREF, "loyalty")),
        (reach.market(CHANNELS, SHOP_CHANNELS),
         Shortcut("channels", "کانال‌ها", reach.market(CHANNELS, SHOP_CHANNELS), "telegram")),
    )


def _panel_work(reach: _Reach) -> tuple[_Offer, ...]:
    """The server, the settings and the person's own package."""
    bot_settings = reach.first("bot_settings", "shop_settings")
    return (
        ("pg_overview" in reach.pages, Shortcut("pg_overview", "پاسارگارد", "/pg", "server")),
        ("pg_nodes" in reach.pages, Shortcut("pg_nodes", "نودها", "/pg/nodes", "nodes")),
        ("my_subscription" in reach.pages, Shortcut("my_subscription", "اشتراک من", "/my-subscription", "card")),
        (bot_settings, Shortcut("bot_settings", "تنظیمات ربات", bot_settings, "bot")),
        (bot_settings and "finance" in reach.pages,
         Shortcut("payment_settings", "کارت بانکی", PAYMENT_SETTINGS_HREF, "card")),
        ("staff_actions" in reach.pages, Shortcut("staff_actions", "گزارش کارکنان", "/staff-actions", "monitor")),
        (reach.is_owner, Shortcut("backup", "بکاپ", "/settings?tab=backup", "download")),
        (reach.is_owner, Shortcut("update", "آپدیت", "/settings?tab=update", "refresh")),
    )


def available_shortcuts(staff: Mapping[str, Any] | None) -> tuple[Shortcut, ...]:
    """Every shortcut this person may open, in the order the window lists them. An address with a #modal opens that window."""
    if not staff:
        return ()
    staff = dict(staff)
    is_owner = bool(is_explicit_owner_staff(staff))
    pages = {
        item.key: item.href
        for section in panel_nav(staff, hierarchy_identity(staff), is_owner=is_owner).sections
        for item in section.items
    }
    reach = _Reach(staff, pages, {section.key: section.href for section in marketing_sections(staff)}, is_owner)
    offers = (*_new_work(reach), *_daily_work(reach), *_panel_work(reach))
    return tuple(shortcut for allowed, shortcut in offers if allowed)


def arrange(
    available: tuple[Shortcut, ...], keys: Iterable[str], default_keys: tuple[str, ...] = DEFAULT_KEYS
) -> HomeShortcuts:
    """Split what is available by the stored keys; a key that is unknown or no longer allowed is passed over."""
    by_key = {shortcut.key: shortcut for shortcut in available}
    chosen = tuple(by_key[key] for key in dict.fromkeys(keys) if key in by_key)[:MAX_SHORTCUTS]
    others = tuple(shortcut for shortcut in available if shortcut not in chosen)
    return HomeShortcuts(chosen, others, available, tuple(key for key in default_keys if key in by_key))


@dataclass(frozen=True, slots=True)
class ShortcutPlace:
    """A home page with its own choice of shortcuts: how its rows are keyed, and what it shows before any choice."""

    key_prefix: str = ""
    default_keys: tuple[str, ...] = DEFAULT_KEYS

    def staff_key(self, staff: Mapping[str, Any]) -> str:
        return f"{self.key_prefix}{staff_dismiss_key(dict(staff))}"[:STAFF_KEY_MAX]


PANEL_HOME = ShortcutPlace()
MINIAPP_HOME = ShortcutPlace("mini:", ("receipts", "tickets", "user", "reports"))


async def load_home_shortcuts(
    session: AsyncSession, staff: Mapping[str, Any], place: ShortcutPlace = PANEL_HOME
) -> HomeShortcuts:
    stored = await session.scalar(
        select(PanelHomeShortcuts.keys).where(PanelHomeShortcuts.staff_key == place.staff_key(staff))
    )
    return arrange(available_shortcuts(staff), place.default_keys if stored is None else stored.split(","), place.default_keys)


async def save_home_shortcuts(
    session: AsyncSession, staff: Mapping[str, Any], keys: Iterable[object], place: ShortcutPlace = PANEL_HOME
) -> HomeShortcuts:
    """Store this person's own choice in its order; ``ValueError`` for a page they may not open or too many."""
    chosen = tuple(dict.fromkeys(str(key) for key in keys))
    available = available_shortcuts(staff)
    if set(chosen) - {shortcut.key for shortcut in available}:
        raise ValueError(UNKNOWN_SHORTCUT)
    if len(chosen) > MAX_SHORTCUTS:
        raise ValueError(TOO_MANY)
    row = insert(PanelHomeShortcuts).values(staff_key=place.staff_key(staff), keys=",".join(chosen))
    await session.execute(row.on_conflict_do_update(
        index_elements=[PanelHomeShortcuts.staff_key], set_={"keys": row.excluded["keys"], "updated_at": func.now()}))
    await session.commit()
    return arrange(available, chosen, place.default_keys)
