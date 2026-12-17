"""Which buttons the main menu shows: «👁 نمایش و پنهان» in the menu editor.

The main menu shows the keys listed in ``menu_order`` (one setting for the customer and the admin
menu); a key that is not listed is hidden. Showing a key puts it back where the catalog order
places it among the shown keys, and hiding one removes it, so the rest keep the order the owner
gave them. «خرید» is always shown. The caller passes the catalog and the current order, so this
module needs nothing from the bot layer.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.screen_editor import EditorActor
from app.services.users import set_settings_bulk

ORDER_SETTING = "menu_order"
ALWAYS_SHOWN = "shop"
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
}
TEXT_UNKNOWN_ITEM = "این دکمه در منوی اصلی نیست."


@dataclass(frozen=True, slots=True)
class MenuItem:
    key: str
    label: str
    shown: bool


def choosable_keys(catalog: Sequence[str], *, for_shop: bool) -> list[str]:
    """Keys the actor may show or hide, in catalog order."""
    return [
        key for key in catalog
        if key != ALWAYS_SHOWN and not (for_shop and key in PLATFORM_ONLY_KEYS)
    ]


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
        order = [item for item in order if item not in PLATFORM_ONLY_KEYS]
    if ALWAYS_SHOWN not in order:
        order.insert(0, ALWAYS_SHOWN)
    if not shown:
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
        payload["show_reseller_apply"] = "0"
    await set_settings_bulk(session, payload, reseller_id=actor.settings_scope)
    return order
