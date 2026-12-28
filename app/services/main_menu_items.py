"""Which buttons the main menu shows: «👁 نمایش و پنهان» in the menu editor.

The main menu shows the keys listed in ``menu_order`` (one setting for the customer and the admin
menu); a key that is not listed is hidden. Showing a key puts it back where the catalog order
places it among the shown keys, and hiding one removes it, so the rest keep the order the owner
gave them. Hiding «خرید» only takes the button away; buying stays open everywhere else, and
``show_shop`` tells an order whose owner hid it from an older one that never listed it. One button
that every customer sees always stays, so the keyboard is never empty. The caller passes the catalog and the current order, so this
module needs nothing from the bot layer.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.representative_rights import level_one_may_create
from app.services.screen_editor import EditorActor
from app.services.shop_menu_order import CHILD_ITEM, child_flag
from app.services.users import set_settings_bulk

ORDER_SETTING = "menu_order"
SHOP_ITEM = "shop"
SHOW_SHOP_SETTING = "show_shop"
# In the menu these are shown to every customer; the others wait for a service, a trial or a feature.
STANDING_KEYS = frozenset({SHOP_ITEM, "wallet", "support"})
# A shop's bot never offers «درخواست نمایندگی».
PLATFORM_ONLY_KEYS = frozenset({"reseller_apply"})
# The main menu screens of the editor whose buttons this module shows and hides.
MAIN_MENU_SCREENS = frozenset({"c.main", "a.main"})
ITEM_LABELS: dict[str, str] = {
    "shop": "خرید",
    "trial": "دریافت تست",
    "services": "سرویس‌ها",
    "connection_status": "وضعیت اتصال",
    "wallet": "کیف پول",
    "support": "پشتیبانی",
    "loyalty": "باشگاه",
    "reseller_apply": "نمایندگی",
    CHILD_ITEM: "خرید پنل فروش",
}
TEXT_UNKNOWN_ITEM = "این دکمه در منوی اصلی نیست."
TEXT_LAST_STANDING = "دست‌کم یکی از «خرید»، «کیف پول» یا «پشتیبانی» باید در منو بماند."
TEXT_SHOP_HIDDEN_MEANS = "پنهان کردن «خرید» فقط دکمه را برمی‌دارد؛ خرید از مینی‌اپ، لینک‌ها و دکمه‌های پیام‌ها باز می‌ماند."
TEXT_CHILD_MEANS = (
    "«خرید پنل فروش» وقتی به مشتری نشان داده می‌شود که پلن زیرمجموعهٔ قابل خرید داشته باشید؛ "
    "کسی که درخواست باز یا پنل فروش دارد، دکمه‌اش را حتی پس از پنهان کردن هم می‌بیند."
)


@dataclass(frozen=True, slots=True)
class MenuItem:
    key: str
    label: str
    shown: bool


def with_shop_item(order: Sequence[str], show_shop: object) -> list[str]:
    """*order* as the menu shows it: «خرید» comes first unless it is listed or the owner hid it."""
    was_hidden = str(show_shop or "").strip() == "0" and not STANDING_KEYS.isdisjoint(order)
    return list(order) if SHOP_ITEM in order or was_hidden else [SHOP_ITEM, *order]


def check_menu_order(order: Sequence[str]) -> None:
    """Refuse an order that leaves some customer without any button."""
    if STANDING_KEYS.isdisjoint(order):
        raise ValueError(TEXT_LAST_STANDING)


def choosable_keys(catalog: Sequence[str], *, for_shop: bool) -> list[str]:
    """Keys the actor may show or hide, in catalog order."""
    return [key for key in catalog if not (for_shop and key in PLATFORM_ONLY_KEYS)]


async def shop_catalog(session: AsyncSession, shop_id: int, catalog: Sequence[str]) -> list[str]:
    """The buttons this shop may put in its menu: selling panels needs the right to have sub-representatives."""
    if await level_one_may_create(session, shop_id):
        return list(catalog)
    return [key for key in catalog if key != CHILD_ITEM]


def menu_items(current_order: Sequence[str], catalog: Sequence[str], *, for_shop: bool) -> list[MenuItem]:
    """Shown keys first in their own order, then the hidden ones in catalog order."""
    choosable = choosable_keys(catalog, for_shop=for_shop)
    shown = [key for key in current_order if key in choosable]
    hidden = [key for key in choosable if key not in shown]
    return [MenuItem(key, ITEM_LABELS.get(key, key), key in shown) for key in (*shown, *hidden)]


def order_with_item(
    current_order: Sequence[str], catalog: Sequence[str], *, key: str, shown: bool, for_shop: bool
) -> list[str]:
    """The new order: *key* added at its catalog place among the shown keys, or removed."""
    if key not in choosable_keys(catalog, for_shop=for_shop):
        raise ValueError(TEXT_UNKNOWN_ITEM)
    order = [item for item in current_order if item != key]
    if for_shop:
        order = [item for item in order if item in choosable_keys(catalog, for_shop=True)]
    if not shown:
        check_menu_order(order)
        return order
    rank = {item: index for index, item in enumerate(catalog)}
    position = len(order)
    for index, item in enumerate(order):
        if rank.get(item, len(catalog)) > rank[key]:
            position = index
            break
    order.insert(position, key)
    return order


async def set_menu_item_shown(
    session: AsyncSession,
    actor: EditorActor,
    *,
    key: str,
    shown: bool,
    current_order: Sequence[str],
    catalog: Sequence[str],
    show_flags: Callable[[list[str]], dict[str, str]],
) -> list[str]:
    """Show or hide *key* in the actor's own main menu and return the saved order.

    The tap carries the wanted state, not a toggle, so repeating it saves the same order.
    ``show_flags`` gives the legacy ``show_*`` settings that follow the order.
    """
    order = order_with_item(current_order, catalog, key=key, shown=shown, for_shop=actor.for_reseller)
    payload = {ORDER_SETTING: ",".join(order), **show_flags(order)}
    if actor.for_reseller:
        payload |= {"show_reseller_apply": "0", **child_flag(order, catalog)}
    await set_settings_bulk(session, payload, reseller_id=actor.settings_scope)
    return order
