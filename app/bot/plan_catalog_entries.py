"""Callbacks of the owner's plan catalog (category labels and add-on packs), shared by the plan lists
and the handler that answers them.

The owner opens the catalog from one audience's plan list: the categories shown are that audience's
and «بازگشت» returns to that list. Shop bots have a single plan list and keep their own back button.
"""

from __future__ import annotations

AUDIENCE_PLAN_LISTS: dict[str, str] = {
    "users": "nv:adm:plans:aud:users",
    "resellers": "nv:adm:plans:aud:resellers",
}
OPEN_CATEGORIES_PREFIX = "pcm:cat:in:"
# Add-on packs extend a customer's service, so only the user plan list offers them.
OPEN_ADDONS_CALLBACK = "pcm:addon:in:users"
