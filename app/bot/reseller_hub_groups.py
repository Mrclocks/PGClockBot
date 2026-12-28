"""Reseller panel groups: which hub entry lives in which group, and where «بازگشت» leads.

The shop panel shows five groups and five direct entries instead of one long list. Every entry keeps its
``nv:res:ra:<action>`` callback, so buttons on older messages still open the same screen;
only the back button of a screen changes, to its group (one step up).
"""

from __future__ import annotations

from dataclasses import dataclass

RESELLER_HOME_CALLBACK = "nv:res:home"
GROUP_CALLBACK_PREFIX = "nv:res:grp:"


@dataclass(frozen=True, slots=True)
class ResellerGroup:
    id: str
    label_key: str
    actions: tuple[str, ...]

    @property
    def callback(self) -> str:
        return f"{GROUP_CALLBACK_PREFIX}{self.id}"

    @property
    def screen_id(self) -> str:
        return f"r.{self.id}"


RESELLER_GROUPS: tuple[ResellerGroup, ...] = (
    ResellerGroup("customers", "btn_res_grp_customers", ("res_users",)),
    ResellerGroup("sales", "btn_res_grp_sales", ("res_plans", "res_orders", "res_payments")),
    ResellerGroup(
        "rewards",
        "btn_res_grp_rewards",
        (
            "res_discounts", "res_random_discounts", "res_discount_rules", "res_gift_codes", "res_cashback",
            "res_referral_gifts", "res_loyalty", "res_campaigns",
        ),
    ),
    ResellerGroup("reports", "btn_res_grp_reports", ("res_dash", "res_reports", "res_funnel")),
    ResellerGroup(
        "account",
        "btn_res_grp_account",
        ("reseller_creds", "res_billing", "res_addon_packs", "res_renew", "res_buy_gb", "res_buy_users"),
    ),
)
# Entries that open straight from the panel home, without a group screen in between. Customer tickets
# are support work the shop answers every day, so they sit on the home beside the customers.
RESELLER_HOME_ACTIONS: tuple[str, ...] = ("res_tickets", "res_child_pricing", "res_broadcast", "res_settings")
# «📥 مرکز اقدام» on the home; it has its own permission, so it is not one of the entries above.
INBOX_DOOR = "inbox"
# The order of the panel home, two doors to a row: ``grp:<id>`` is a group, anything else a home entry.
RESELLER_HOME_LAYOUT: tuple[str, ...] = (
    "grp:customers", "res_tickets", "res_child_pricing", "grp:sales", "grp:rewards", "res_broadcast", "grp:reports",
    "grp:account", INBOX_DOOR, "res_settings",
)
# Groups of earlier releases; their callbacks on older messages open the panel home.
RETIRED_GROUP_IDS: frozenset[str] = frozenset({"daily", "shop", "reps"})
# Entries opened from another screen for staff who may open that screen, and where their «بازگشت» leads: campaigns
# live in the group-message hub (handlers/shop_broadcast.CB_HUB; a string here so this module imports nothing from
# the handlers). Staff without group messages find the entry in its group instead.
NESTED_ACTIONS: dict[str, str] = {"res_campaigns": "shp:bc:hub"}
# The entry whose presence moves a nested entry out of its group.
_NESTED_UNDER: dict[str, str] = {"res_campaigns": "res_broadcast"}
_BY_ID = {group.id: group for group in RESELLER_GROUPS}
_BY_ACTION = {action: group for group in RESELLER_GROUPS for action in group.actions}
# Screens reached from a queue shortcut rather than a hub entry.
_BY_ACTION["res_cancellations"] = _BY_ID["sales"]
# Extra group buttons gated by their own permission (``nav_inline._reseller_group_extras``).
_BY_ACTION["res_order_purge"] = _BY_ID["sales"]
_BY_ACTION["res_deposits"] = _BY_ID["sales"]
# No button opens it any more; buttons on older messages still do.
_BY_ACTION["res_stats"] = _BY_ID["reports"]


def reseller_group(group_id: str) -> ResellerGroup | None:
    return _BY_ID.get(group_id)


def group_entries(group: ResellerGroup, entries: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The hub entries of ``group``, in the group's order; a nested entry is left to its parent screen."""
    by_action = dict(entries)
    return [
        (action, by_action[action])
        for action in group.actions
        if by_action.get(action) and _NESTED_UNDER.get(action) not in by_action
    ]


def home_entries(entries: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The hub entries shown on the panel home, in ``RESELLER_HOME_ACTIONS`` order."""
    by_action = dict(entries)
    return [(action, by_action[action]) for action in RESELLER_HOME_ACTIONS if by_action.get(action)]


def back_callback_for(action: str, *, nested: bool = True) -> str:
    """Where «بازگشت» on the screen behind ``action`` leads: its parent screen when ``nested``, its group, else the panel."""
    if nested and action in NESTED_ACTIONS:
        return NESTED_ACTIONS[action]
    group = _BY_ACTION.get(action)
    return group.callback if group else RESELLER_HOME_CALLBACK
