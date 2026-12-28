"""The saved order of a shop's main menu, with the buttons only a shop's bot can have.

«خرید پنل فروش» shows in every shop that may have sub-representatives until its owner hides it, so an order saved
before the button existed gets it at the end; ``show_child_apply`` tells that apart from an order it was hidden from.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

CHILD_ITEM = "child_apply"
SHOW_CHILD_SETTING = "show_child_apply"
CHILD_LABEL_KEY, CHILD_OWN_LABEL_KEY = "btn_child_apply", "btn_child_own"
# The same place in the menu once the customer has a panel of their own; it opens the same screen.
CHILD_OWN_ACTION = "child_own"
CHILD_MENU_DEFAULTS: dict[str, str] = {
    SHOW_CHILD_SETTING: "1",
    CHILD_LABEL_KEY: "🤝 خرید پنل فروش",
    CHILD_OWN_LABEL_KEY: "🤝 پنل فروش من",
}
_NEVER_IN_SHOPS = frozenset({"reseller_apply", "miniapp"})


def _is_off(show_child: object) -> bool:
    return str(show_child or "").strip() == "0"


def child_is_hidden(ui: Mapping[str, str]) -> bool:
    """Whether the owner took the button off the menu these settings describe."""
    return _is_off(ui.get(SHOW_CHILD_SETTING)) and CHILD_ITEM not in str(ui.get("menu_order") or "").split(",")


def shop_menu_order(raw: object, show_child: object) -> list[str]:
    """A shop's stored order as its bot reads it."""
    order = [key for part in str(raw or "").split(",") if (key := part.strip()) and key not in _NEVER_IN_SHOPS]
    if CHILD_ITEM not in order and not _is_off(show_child):
        order.append(CHILD_ITEM)
    return order


def child_flag(order: Collection[str], catalog: Sequence[str]) -> dict[str, str]:
    """What to save beside a new order; nothing when the shop was not offered the button, so it was not hidden either."""
    return {SHOW_CHILD_SETTING: "1" if CHILD_ITEM in order else "0"} if CHILD_ITEM in catalog else {}
