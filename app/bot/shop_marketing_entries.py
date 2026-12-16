"""Entries of the discount and customer-behaviour screens, shared by the hubs and their handler."""

from __future__ import annotations

from app.bot.hub_entries import HubEntry

DISCOUNTS_CALLBACK = "dsc:l"
FUNNEL_CALLBACK = "fnl:v"
ADMIN_DISCOUNTS = HubEntry("btn_adm_discounts", DISCOUNTS_CALLBACK, "🏷 تخفیف‌ها")
ADMIN_FUNNEL = HubEntry("btn_adm_funnel", FUNNEL_CALLBACK, "🧭 رفتار کاربران")

# Invite gift, random discount and automatic discount screens (owner rewards hub, shop rewards group).
REFERRAL_GIFTS_CALLBACK = "rfg:h"
RANDOM_DISCOUNTS_CALLBACK = "rnd:h"
DISCOUNT_RULES_CALLBACK = "drl:h"
ADMIN_REFERRAL_GIFTS = HubEntry("btn_adm_referral_gifts", REFERRAL_GIFTS_CALLBACK, "🎁 هدیهٔ دعوت")
ADMIN_RANDOM_DISCOUNTS = HubEntry("btn_adm_random_discounts", RANDOM_DISCOUNTS_CALLBACK, "🎲 تخفیف تصادفی")
ADMIN_DISCOUNT_RULES = HubEntry("btn_adm_discount_rules", DISCOUNT_RULES_CALLBACK, "⚙️ تخفیف خودکار")
# Shop hub actions of the same screens (reseller_hub_groups places them in the rewards group).
SHOP_REFERRAL_GIFTS_ACTION = "res_referral_gifts"
SHOP_RANDOM_DISCOUNTS_ACTION = "res_random_discounts"
SHOP_DISCOUNT_RULES_ACTION = "res_discount_rules"
