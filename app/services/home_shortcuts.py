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
from app.services.finance_tabs import REPORTS_HREF
from app.services.identity_chrome import hierarchy_identity
from app.services.inbox_dismissals import staff_dismiss_key
from app.services.marketing_nav import BROADCAST, DISCOUNTS, GIFT_CODES, SHOP_BROADCAST, marketing_sections
from app.services.nav_areas import panel_nav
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

    @property
    def limit(self) -> int:
        return MAX_SHORTCUTS

    @property
    def columns(self) -> int:
        count = len(self.chosen)
        return _COLUMNS_FOR.get(count, max(1, min(count, MAX_COLUMNS)))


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
    marketing = {section.key: section.href for section in marketing_sections(staff)}
    authz = authz_from_staff(staff)
    in_shop = staff.get("role") in ("admin", "reseller")

    def shop(permission: str) -> bool:
        return in_shop and can_shop(authz, permission)

    broadcast = marketing.get(BROADCAST) or marketing.get(SHOP_BROADCAST)
    offered: tuple[tuple[Any, Shortcut], ...] = (
        (shop(DEPOSITS_PERMISSION), Shortcut("sale", "فروش دستی", "/deposits/new", "coins")),
        ({"users", "customers"} & pages.keys(), Shortcut("user", "کاربر جدید", "/users#modal-user-create", "users")),
        ("plans" in pages, Shortcut("plan", "پلن جدید", "/plans#modal-plan-unified", "plans")),
        (broadcast, Shortcut("broadcast", "پیام گروهی", f"{broadcast}#modal-bc-new", "megaphone")),
        (GIFT_CODES in marketing, Shortcut("gift_code", "کد هدیه", "/gift-codes#modal-gift-new", "gift")),
        (DISCOUNTS in marketing, Shortcut("discount", "تخفیف جدید", "/catalog-discounts#modal-discount-new", "discounts")),
        (shop("payments"), Shortcut("receipts", "رسیدها", "/finance?tab=waiting", "receipt")),
        ("tickets" in pages, Shortcut("tickets", "پشتیبانی", "/tickets", "ticket")),
        (shop("orders"), Shortcut("orders", "سفارش‌ها", "/finance?tab=orders", "cart")),
        ("finance" in pages, Shortcut("reports", "گزارش مالی", REPORTS_HREF, "sales")),
        ("pg_users" in pages, Shortcut("pg_users", "کاربران پاسارگارد", "/pg/users", "user")),
        (is_owner, Shortcut("backup", "بکاپ", "/settings?tab=backup", "download")),
    )
    return tuple(shortcut for allowed, shortcut in offered if allowed)


def arrange(available: tuple[Shortcut, ...], keys: Iterable[str]) -> HomeShortcuts:
    """Split what is available by the stored keys; a key that is unknown or no longer allowed is passed over."""
    by_key = {shortcut.key: shortcut for shortcut in available}
    chosen = tuple(by_key[key] for key in dict.fromkeys(keys) if key in by_key)[:MAX_SHORTCUTS]
    return HomeShortcuts(chosen, tuple(shortcut for shortcut in available if shortcut not in chosen), available)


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
    return arrange(available_shortcuts(staff), place.default_keys if stored is None else stored.split(","))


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
    return arrange(available, chosen)
