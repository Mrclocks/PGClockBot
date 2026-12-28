"""Callbacks of the owner's plan catalog (category labels and add-on packs), shared by the plan lists
and the handler that answers them.

The owner opens the catalog from one audience's plan list: the categories shown are that audience's
and «بازگشت» returns to that list. A shop bot has the customer plans, whose «بازگشت» is its plans hub, and a
representative that makes sub-representatives also has the packages it offers them.
"""

from __future__ import annotations

from app.bot.sub_representative_entries import PACKAGES_CALLBACK

AUDIENCE_PLAN_LISTS: dict[str, str] = {
    "users": "nv:adm:plans:aud:users",
    "resellers": "nv:adm:plans:aud:resellers",
}
# A shop bot has one plan list: «بازگشت» opens its plans hub.
HUB_BACK_CALLBACK = "pcm:back"
SHOP_AUDIENCE_LISTS: dict[str, str] = {"users": HUB_BACK_CALLBACK, "children": PACKAGES_CALLBACK}
OPEN_CATEGORIES_PREFIX = "pcm:cat:in:"
# Add-on packs extend a customer's service, so only the user plan list offers them.
OPEN_ADDONS_CALLBACK = "pcm:addon:in:users"
