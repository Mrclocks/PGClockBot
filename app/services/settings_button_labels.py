"""Button-label field groups for Telegram / web settings hubs.

Telegram settings keep ≤8 fields per screen; groups map to related IA
categories (main menu, wallet submenu, pay methods, admin keyboard, …).

``PLATFORM_ONLY_BTN_KEYS`` must never appear on reseller/shop settings
(bot or web) — platform apply / admin keyboard labels.
"""

from __future__ import annotations

Field = tuple[str, str, str]

# Platform-only labels — shop/reseller must not edit these.
PLATFORM_ONLY_BTN_KEYS: frozenset[str] = frozenset(
    {
        "btn_reseller_apply",
        "btn_admin",
        "btn_reseller_creds",
        "btn_adm_orders",
        "btn_adm_payments",
        "btn_adm_tickets",
        "btn_adm_payg_review",
        "btn_adm_outage_reports",
        "btn_adm_plans",
        "btn_adm_pg",
        "btn_adm_users",
        "btn_adm_settings",
        "btn_adm_broadcast",
        "btn_adm_preview",
        "btn_adm_edit_mode",
        "btn_adm_quick_links",
        "btn_adm_command_center",
        "btn_adm_search",
        "btn_adm_inbox",
        "btn_adm_hub_ops",
        "btn_adm_hub_people",
        "btn_adm_hub_product",
        "btn_adm_hub_marketing",
        "btn_adm_hub_system",
        "btn_adm_hub_reports",
        "btn_adm_hub_server",
        "btn_adm_hub_support",
        "btn_adm_dash",
        "btn_adm_reports",
        "btn_adm_resellers",
        "btn_adm_loyalty",
        "btn_adm_backup",
        "btn_adm_exit_preview",
        # Only the owner turns a whole shop off.
        "btn_shop_hold_open",
    }
)

# --- Shop / customer-facing button groups (Telegram subsection payloads) ---

BTN_MAIN_MENU: list[Field] = [
    ("btn_shop", "خرید", "text"),
    ("btn_services", "سرویس‌ها", "text"),
    ("btn_wallet", "کیف پول", "text"),
    ("btn_support", "پشتیبانی", "text"),
    ("btn_restart", "شروع مجدد", "text"),
    ("btn_loyalty", "باشگاه مشتریان", "text"),
    ("btn_reseller_apply", "درخواست نمایندگی", "text"),
    ("btn_wholesale", "فروش عمده", "text"),
]

# Only a shop's bot sells sub-representation, so the platform's own settings do not list these.
BTN_CHILDREN: list[Field] = [
    ("btn_child_apply", "خرید پنل فروش", "text"),
    ("btn_child_own", "پنل فروش من", "text"),
]
SHOP_ONLY_GROUP = "دکمه‌های فروش زیرمجموعه"

BTN_WALLET_SUB: list[Field] = [
    ("btn_wallet_topup", "شارژ کیف پول", "text"),
    ("btn_wallet_tx", "تراکنش‌ها", "text"),
]

BTN_SUPPORT_SUB: list[Field] = [
    ("btn_support_new", "تیکت جدید", "text"),
    ("btn_support_list", "تیکت‌های من", "text"),
    ("btn_outage_report", "گزارش قطعی", "text"),
]

BTN_LOYALTY_SUB: list[Field] = [
    ("btn_referral", "دعوت دوستان", "text"),
    ("btn_loy_points", "امتیاز من", "text"),
    ("btn_loy_rewards", "جوایز", "text"),
    ("btn_loy_wheel", "چرخ شانس", "text"),
    ("btn_loy_history", "تاریخچه باشگاه", "text"),
]

BTN_SERVICE_ACTIONS: list[Field] = [
    ("btn_renew", "تمدید", "text"),
    ("btn_svc_addon", "حجم / زمان", "text"),
    ("btn_sub_link", "لینک و QR", "text"),
    ("btn_guides", "آموزش‌ها", "text"),
    ("btn_cancel", "انصراف", "text"),
]

BTN_NAV: list[Field] = [
    ("btn_menu_home", "منوی اصلی", "text"),
    ("btn_back", "بازگشت", "text"),
    ("btn_guide", "راهنما", "text"),
    ("btn_faq", "سوالات", "text"),
]

# The navigation group's entries under the admin and reseller audiences (see shop_button_subs).
ADMIN_NAV_SUB = "btn_adm_nav"
RESELLER_NAV_SUB = "btn_res_nav"
# The hold group's entries under the admin and reseller audiences.
ADMIN_HOLD_SUB = "btn_adm_hold"
RESELLER_HOLD_SUB = "btn_res_hold"
# Groups a shop never sees: a shop bot has no admin panel.
PLATFORM_ONLY_SUBS = frozenset({ADMIN_NAV_SUB, ADMIN_HOLD_SUB})

BTN_ROLES: list[Field] = [
    ("btn_admin", "پنل ادمین", "text"),
    ("btn_reseller", "پنل نماینده", "text"),
    ("btn_reseller_creds", "اطلاعات ورود نماینده", "text"),
]

BTN_ADMIN_OPS: list[Field] = [
    ("btn_adm_orders", "سفارش‌ها", "text"),
    ("btn_adm_payments", "رسیدها", "text"),
    ("btn_adm_tickets", "تیکت‌ها", "text"),
    ("btn_adm_plans", "فروش و پلن‌ها", "text"),
    ("btn_adm_pg", "پاسارگارد", "text"),
    ("btn_adm_payg_review", "بازبینی هزینه‌های مصرف", "text"),
    ("btn_adm_outage_reports", "گزارش قطعی", "text"),
]

BTN_ADMIN_SYS: list[Field] = [
    ("btn_adm_users", "کاربران", "text"),
    ("btn_adm_settings", "تنظیمات", "text"),
    ("btn_adm_broadcast", "پیام گروهی", "text"),
    ("btn_adm_preview", "پیش‌نمایش کاربر", "text"),
    ("btn_adm_st_find", "تنظیمات: جستجو", "text"),
    ("btn_adm_staff_audit", "گزارش کارکنان", "text"),
    ("btn_adm_service_shop_review", "تعیین فروشگاه سرویس", "text"),
]

# btn_miniapp is not offered: the Mini App opens from Telegram's menu button, and that label only
# keeps old reply keyboards working (reply_keyboards maps it), so editing it would change nothing visible.
BTN_STORE_EXTRA: list[Field] = [
    ("btn_buy_continue", "ادامه خرید", "text"),
]

# The shop's first step; a shop renames its own copy, like the other customer buttons.
BTN_SHOP_KINDS: list[Field] = [
    ("btn_shop_kind_trial", "تست", "text"),
    ("btn_trial", "دریافت تست (کیبورد اصلی)", "text"),
    ("btn_shop_kind_fixed", "پلن ثابت", "text"),
    ("btn_shop_kind_custom", "پلن دلخواه", "text"),
]

BTN_ADMIN_HUBS: list[Field] = [
    ("btn_adm_hub_marketing", "تخفیف و جوایز", "text"),
    ("btn_adm_hub_reports", "گزارش‌ها", "text"),
    ("btn_adm_hub_server", "پاسارگارد", "text"),
    ("btn_adm_hub_support", "پشتیبانی", "text"),
    ("btn_adm_edit_mode", "حالت ویرایش منوها", "text"),
    ("btn_adm_quick_links", "لینک‌های سریع", "text"),
    ("btn_adm_command_center", "مرکز فرمان", "text"),
]

BTN_ADMIN_HUB_ITEMS: list[Field] = [
    ("btn_adm_dash", "داشبورد", "text"),
    ("btn_adm_reports", "گزارش مالی", "text"),
    ("btn_adm_resellers", "نمایندگان", "text"),
    ("btn_adm_loyalty", "باشگاه (ادمین)", "text"),
    ("btn_adm_backup", "بکاپ / ریستور", "text"),
    ("btn_adm_exit_preview", "خروج از پیش‌نمایش", "text"),
    ("btn_adm_search", "جستجو", "text"),
    ("btn_adm_inbox", "مرکز اقدام", "text"),
]

BTN_ADMIN_SERVICE_CARE: list[Field] = [
    ("btn_adm_trust", "اعتماد مشتریان", "text"),
    ("btn_adm_deposits", "واریزها", "text"),
    ("btn_adm_hand_sale", "فروش دستی", "text"),
    ("btn_adm_service_cleanup", "پاکسازی سرویس‌ها", "text"),
    ("btn_adm_server_tools", "سلامت و نگهداری سرور", "text"),
    ("btn_adm_order_purge", "حذف سفارش‌های رهاشده", "text"),
]


# Submenu labels that used to be fixed in code (≤8 fields per Telegram screen).
BTN_ADMIN_PG: list[Field] = [
    ("btn_pg_stats", "نمای کلی پاسارگارد", "text"),
    ("btn_pg_users", "کاربران پاسارگارد", "text"),
    ("btn_pg_create", "ساخت کاربر", "text"),
    ("btn_pg_search", "جستجوی کاربر", "text"),
    ("btn_pg_nodes", "نودها", "text"),
    ("btn_pg_group", "گروه‌ها", "text"),
    ("btn_pg_template", "قالب‌ها", "text"),
]

BTN_ADMIN_PG_MORE: list[Field] = [
    ("btn_pg_hosts", "هاست‌ها", "text"),
    ("btn_pg_inbounds", "اینباندها", "text"),
    ("btn_pg_admins", "ادمین‌ها", "text"),
    ("btn_pg_roles", "نقش‌ها", "text"),
]

BTN_ADMIN_PEOPLE_SUB: list[Field] = [
    ("btn_adm_users_list", "لیست کاربران", "text"),
    ("btn_adm_users_search", "جستجو", "text"),
    ("btn_adm_res_list", "لیست نمایندگان", "text"),
    ("btn_adm_res_search", "جستجوی نماینده", "text"),
    ("btn_adm_res_apps", "درخواست‌های نمایندگی", "text"),
    ("btn_adm_res_add", "افزودن نماینده", "text"),
]

BTN_ADMIN_SETTINGS_TOP: list[Field] = [
    ("btn_adm_stg_bot", "تنظیمات: گروه ظاهر و متن‌ها", "text"),
    ("btn_adm_stg_sale", "تنظیمات: گروه فروش و پرداخت", "text"),
    ("btn_adm_stg_customer", "تنظیمات: گروه مشتری و سرویس", "text"),
    ("btn_adm_stg_system", "تنظیمات: گروه سیستم و نمایندگان", "text"),
]

BTN_ADMIN_SETTINGS_SUB: list[Field] = [
    ("btn_adm_st_menu", "تنظیمات: ظاهر و دکمه‌ها", "text"),
    ("btn_adm_st_shop", "تنظیمات: فروشگاه و ربات", "text"),
    ("btn_adm_st_texts", "تنظیمات: متن پیام‌ها", "text"),
    ("btn_adm_st_pay", "تنظیمات: پرداخت", "text"),
    ("btn_adm_st_buy", "تنظیمات: خرید", "text"),
    ("btn_adm_st_trial", "تنظیمات: اکانت تست", "text"),
]

BTN_ADMIN_SETTINGS_MORE: list[Field] = [
    ("btn_adm_st_access", "تنظیمات: امکانات سرویس مشتری", "text"),
    ("btn_adm_st_loyalty", "تنظیمات: باشگاه و دعوت", "text"),
    ("btn_adm_st_limits", "تنظیمات: ورود و عضویت", "text"),
    ("btn_adm_st_support", "تنظیمات: پشتیبانی و آموزش", "text"),
    ("btn_adm_st_notify", "تنظیمات: اعلان‌ها", "text"),
    ("btn_adm_st_resellers", "تنظیمات: نمایندگان", "text"),
    ("btn_adm_st_backup", "تنظیمات: بکاپ و نگهداری", "text"),
]

BTN_ADMIN_SETTINGS_GROUPS: list[Field] = [
    ("btn_adm_st_labels", "ظاهر و دکمه‌ها: متن دکمه‌ها", "text"),
    ("btn_adm_st_colors", "ظاهر و دکمه‌ها: رنگ دکمه‌ها", "text"),
]

BTN_ADMIN_BACKUP: list[Field] = [
    ("btn_backup_create", "ساخت بکاپ", "text"),
    ("btn_backup_create_env", "بکاپ همراه .env", "text"),
    ("btn_backup_upload", "آپلود فایل بکاپ", "text"),
    ("btn_backup_refresh", "تازه‌سازی لیست بکاپ", "text"),
    ("btn_backup_settings", "تنظیمات بکاپ", "text"),
]
BTN_ADMIN_BROADCAST: list[Field] = [
    ("btn_adm_bc_new", "پیام گروهی: پیام جدید", "text"),
    ("btn_bc_aud_all", "پیام همگانی: همه", "text"),
    ("btn_bc_aud_users", "پیام همگانی: کاربران", "text"),
    ("btn_bc_aud_resellers", "پیام همگانی: نمایندگان", "text"),
    ("btn_bc_aud_admins", "پیام همگانی: ادمین‌ها", "text"),
]

BTN_ADMIN_PLANS_SUB: list[Field] = [
    ("btn_adm_plans_aud_users", "پلن‌های کاربران", "text"),
    ("btn_adm_plans_aud_resellers", "پلن‌های نمایندگان", "text"),
    ("btn_adm_plans_add", "افزودن پلن", "text"),
    ("btn_adm_plans_categories", "دسته‌ها", "text"),
    ("btn_adm_plans_addons", "بسته حجم و زمان", "text"),
    ("btn_adm_plans_view", "مشاهده پلن‌ها", "text"),
]

BTN_ADMIN_MARKETING_SUB: list[Field] = [
    ("btn_adm_gift_codes", "کدهای هدیه", "text"),
    ("btn_adm_campaigns", "کمپین‌ها", "text"),
    ("btn_adm_cashback", "کش‌بک", "text"),
    ("btn_adm_trial_users", "کاربران تست", "text"),
    ("btn_adm_broadcast_history", "تاریخچهٔ ارسال‌ها", "text"),
    ("btn_adm_channels", "کانال‌ها", "text"),
    ("btn_adm_discounts", "تخفیف‌ها", "text"),
    ("btn_adm_funnel", "رفتار کاربران", "text"),
]

BTN_ADMIN_REWARDS_MORE: list[Field] = [
    ("btn_adm_referral_gifts", "هدیهٔ دعوت", "text"),
    ("btn_adm_random_discounts", "تخفیف تصادفی", "text"),
    ("btn_adm_discount_rules", "تخفیف خودکار", "text"),
]

BTN_SERVICE_MORE: list[Field] = [
    ("btn_svc_more", "بیشتر", "text"),
    ("btn_svc_wireguard", "فایل WireGuard", "text"),
    ("btn_svc_auto", "تمدید خودکار", "text"),
    ("btn_svc_cancel", "درخواست لغو سرویس", "text"),
    ("btn_svc_delete", "حذف سرویس", "text"),
    ("btn_svc_add_existing", "اتصال اشتراک قبلی", "text"),
]

# A group of its own: with «مدیریت سرویس» they would pass the per-screen field budget.
BTN_SERVICE_PAUSE_TRANSFER: list[Field] = [
    ("btn_svc_freeze", "توقف موقت سرویس", "text"),
    ("btn_svc_unfreeze", "ادامهٔ سرویس", "text"),
    ("btn_svc_emergency", "سرویس اضطراری", "text"),
    ("btn_svc_transfer", "انتقال به شخص دیگر", "text"),
    ("btn_svc_transfer_cancel", "لغو لینک انتقال", "text"),
    ("btn_svc_link_reset", "تغییر لینک اشتراک", "text"),
    ("btn_svc_reserve", "رزرو پلن", "text"),
    ("btn_svc_name", "نام‌گذاری سرویس", "text"),
]

# Turning a service, a customer or a shop off: listed under both the admin and the reseller panel.
BTN_HOLD: list[Field] = [
    ("btn_svc_hold_open", "غیرفعال‌سازی / فعال‌سازی سرویس", "text"),
    ("btn_customer_hold_open", "غیرفعال‌سازی / فعال‌سازی حساب مشتری", "text"),
    ("btn_shop_hold_open", "غیرفعال‌سازی کامل نماینده", "text"),
    ("btn_hold_apply", "غیرفعال کن", "text"),
    ("btn_hold_release", "فعال‌سازی دوباره", "text"),
]
BTN_ADMIN_PLAN_KINDS: list[Field] = [
    ("btn_adm_plans_kind_res_fixed", "پلن ثابت", "text"),
    ("btn_adm_plans_kind_res_payg", "پلن مصرفی", "text"),
    ("btn_adm_plans_kind_res_addon_vol", "بسته حجم", "text"),
    ("btn_adm_plans_kind_res_addon_users", "بسته کاربر", "text"),
]

BTN_ADMIN_LOYALTY_SUB: list[Field] = [
    ("btn_adm_loy_overview", "نمای کلی", "text"),
    ("btn_adm_loy_rules", "قوانین امتیاز", "text"),
    ("btn_adm_loy_rewards", "جوایز", "text"),
    ("btn_adm_loy_tiers", "سطوح", "text"),
    ("btn_adm_loy_settings", "تنظیمات باشگاه", "text"),
    ("btn_adm_loy_ref_text", "متن دعوت", "text"),
]

BTN_RESELLER_GROUPS: list[Field] = [
    ("btn_res_grp_customers", "گروه مشتریان", "text"),
    ("btn_res_grp_reps", "گروه نمایندگان", "text"),
    ("btn_res_grp_sales", "گروه فروش و پلن‌ها", "text"),
    ("btn_res_grp_rewards", "گروه تخفیف و جوایز", "text"),
    ("btn_res_grp_reports", "گروه گزارش‌ها", "text"),
    ("btn_res_grp_account", "گروه حساب من", "text"),
]

# The tools on the shop panel home and in its groups; kept apart so each list stays within the 8-field budget.
BTN_RESELLER_TOOLS: list[Field] = [
    ("btn_res_quick_links", "لینک‌های سریع", "text"),
    ("btn_res_channels", "کانال‌ها", "text"),
    ("btn_res_command_center", "مرکز فرمان", "text"),
    ("btn_res_search", "جستجو", "text"),
    ("btn_res_hand_sale", "فروش دستی", "text"),
]

BTN_RESELLER_HUB: list[Field] = [
    ("btn_res_dash", "داشبورد", "text"),
    ("btn_res_users", "مشتریان من", "text"),
    ("btn_res_add_rep", "افزودن نماینده", "text"),
    ("btn_res_reports", "گزارش مالی", "text"),
    ("btn_res_stats", "آمار", "text"),
    ("btn_res_plans", "پلن‌های فروش", "text"),
    ("btn_res_orders", "سفارش‌های مشتریان", "text"),
    ("btn_res_payments", "رسیدهای در انتظار", "text"),
]

BTN_RESELLER_HUB_MORE: list[Field] = [
    ("btn_res_tickets", "تیکت‌های مشتریان", "text"),
    ("btn_res_loyalty", "باشگاه مشتریان", "text"),
    ("btn_res_broadcast", "پیام گروهی", "text"),
    ("btn_res_settings", "تنظیمات فروشگاه", "text"),
    ("btn_res_billing", "کیف پول", "text"),
    ("btn_res_addon_packs", "بسته‌های حجم/کاربر", "text"),
    ("btn_res_renew", "تمدید سرویس", "text"),
    ("btn_res_deposits", "واریزها", "text"),
]

# Kept separate so hub / hub_more stay within the Telegram 8-field screen budget.
BTN_RESELLER_HUB_EXTRA: list[Field] = [
    ("btn_res_child_pricing", "زیرمجموعه‌های من", "text"),
    ("btn_res_cashback", "کش‌بک", "text"),
    ("btn_res_trial_users", "کاربران تست", "text"),
    ("btn_res_staff_audit", "گزارش کارکنان", "text"),
    ("btn_res_service_cleanup", "پاکسازی سرویس‌ها", "text"),
    ("btn_res_trust", "اعتماد مشتریان", "text"),
    ("btn_res_order_purge", "حذف سفارش‌های رهاشده", "text"),
    ("btn_res_inbox", "مرکز اقدام", "text"),
]

BTN_RESELLER_MARKETING: list[Field] = [
    ("btn_res_gift_codes", "کد هدیه", "text"),
    ("btn_res_campaigns", "کمپین‌ها", "text"),
    ("btn_res_discounts", "تخفیف‌ها", "text"),
    ("btn_res_funnel", "رفتار کاربران", "text"),
    ("btn_res_referral_gifts", "هدیهٔ دعوت", "text"),
    ("btn_res_random_discounts", "تخفیف تصادفی", "text"),
    ("btn_res_discount_rules", "تخفیف خودکار", "text"),
]

# «📣 کانال‌ها»: adding a channel, and Telegram's channel picker that keyboard opens (owner and shops alike).
BTN_CHANNELS: list[Field] = [
    ("btn_channel_add", "افزودن کانال", "text"),
    ("btn_channel_pick", "انتخاب کانال (کیبورد)", "text"),
    ("btn_channel_cancel", "انصراف از انتخاب کانال", "text"),
]

BTN_RESELLER_PLANS_SUB: list[Field] = [
    ("btn_res_plan_add", "پلن جدید", "text"),
    ("btn_res_plan_categories", "دسته‌ها", "text"),
    ("btn_res_plan_addons", "بسته حجم/زمان", "text"),
]

BTN_RESELLER_SETTINGS_SUB: list[Field] = [
    ("btn_res_st_menu", "ظاهر و دکمه‌ها", "text"),
    ("btn_res_st_shop", "فروشگاه و ربات", "text"),
    ("btn_res_st_texts", "متن پیام‌ها", "text"),
    ("btn_res_st_pay", "پرداخت", "text"),
    ("btn_res_st_buy", "خرید", "text"),
    ("btn_res_st_trial", "اکانت تست", "text"),
]

BTN_CONNECTION_STATUS: list[Field] = [
    ("btn_connection_status", "وضعیت سرورها (منوی کاربر)", "text"),
    ("btn_connection_status_admin", "وضعیت اتصال (پنل ادمین)", "text"),
]

BTN_RESELLER_SETTINGS_MORE: list[Field] = [
    ("btn_res_st_access", "امکانات سرویس مشتری", "text"),
    ("btn_res_st_loyalty", "باشگاه و دعوت", "text"),
    ("btn_res_st_limits", "ورود و عضویت", "text"),
    ("btn_res_st_support", "پشتیبانی و آموزش", "text"),
    ("btn_res_st_notify", "اعلان‌ها", "text"),
    ("btn_res_st_bot", "ربات", "text"),
]

# Admin submenu labels: platform-only like the admin hub labels above.
PLATFORM_ONLY_BTN_KEYS = PLATFORM_ONLY_BTN_KEYS | frozenset(
    key
    for group in (
        BTN_ADMIN_PG,
        BTN_ADMIN_PG_MORE,
        BTN_ADMIN_SERVICE_CARE,
        BTN_ADMIN_PEOPLE_SUB,
        BTN_ADMIN_SETTINGS_TOP,
        BTN_ADMIN_SETTINGS_SUB,
        BTN_ADMIN_SETTINGS_MORE,
        BTN_ADMIN_SETTINGS_GROUPS,
        BTN_ADMIN_BACKUP,
        BTN_ADMIN_BROADCAST,
        BTN_ADMIN_PLANS_SUB,
        BTN_ADMIN_PLAN_KINDS,
        BTN_ADMIN_LOYALTY_SUB,
        BTN_ADMIN_MARKETING_SUB,
        BTN_ADMIN_REWARDS_MORE,
    )
    for key, _label, _kind in group
) | frozenset(
    {
        "btn_adm_st_find",
        "btn_connection_status_admin",
        "btn_adm_staff_audit",
        "btn_adm_service_shop_review",
    }
)


def appearance_button_subs() -> list[tuple]:
    """Owner-only button labels that no other settings screen exposes."""
    return [
        ("btn_adm_hubs", "دکمه‌های ادمین — گروه‌ها", BTN_ADMIN_HUBS),
        ("btn_adm_items", "دکمه‌های ادمین — بخش‌ها", BTN_ADMIN_HUB_ITEMS),
    ]


# Shared pay-method button labels (attached beside each method screen).
BTN_PAY_WALLET_DISCOUNT: list[Field] = [
    ("btn_pay_wallet", "پرداخت از کیف پول", "text"),
    ("btn_pay_discount", "کد تخفیف", "text"),
]

BTN_PAY_CARD: list[Field] = [("btn_pay_card", "متن دکمه کارت", "text")]
BTN_PAY_GATEWAY: list[Field] = [("btn_pay_gateway", "متن دکمه درگاه", "text")]
BTN_PAY_CRYPTO: list[Field] = [("btn_pay_crypto", "متن دکمه رمزارز", "text")]
BTN_PAY_STARS: list[Field] = [("btn_pay_stars", "متن دکمه استارز", "text")]
BTN_PAY_PSP: list[Field] = [("btn_pay_psp", "متن دکمه درگاه API", "text")]
BTN_PAY_BBC: list[Field] = [("btn_pay_bbc", "متن دکمه بزن به کارت", "text")]
BTN_PAY_CARDPAY: list[Field] = [("btn_pay_cardpay", "متن دکمه CardPay", "text")]


def filter_btn_fields(
    fields: list[Field], *, include_platform: bool
) -> list[Field]:
    if include_platform:
        return list(fields)
    return [f for f in fields if f[0] not in PLATFORM_ONLY_BTN_KEYS]


# Button texts that used to sit beside their feature's settings. Every button text has one place
# in the bot settings, «متن دکمه‌ها»; the menu editor also changes them on the menus themselves.
BTN_PAY_METHODS: list[Field] = [
    *BTN_PAY_WALLET_DISCOUNT,
    *BTN_PAY_CARD,
    *BTN_PAY_GATEWAY,
    *BTN_PAY_PSP,
    *BTN_PAY_BBC,
    *BTN_PAY_CARDPAY,
    *BTN_PAY_CRYPTO,
    *BTN_PAY_STARS,
]
BTN_ENTRY_AND_TERMS: list[Field] = [
    ("btn_force_join", "کانال اجباری: لینک کانال", "text"),
    ("btn_force_join_check", "کانال اجباری: بررسی عضویت", "text"),
    ("terms_entry_btn", "موافقت با قوانین ورود", "text"),
    ("terms_buy_user_btn", "موافقت با قوانین خرید کاربر", "text"),
    ("terms_buy_reseller_btn", "موافقت با قوانین خرید نماینده", "text"),
]
BTN_GUIDE_LINKS: list[Field] = [("btn_guide_open_link", "آموزش اتصال: لینک اشتراک", "text")]
# The reseller purchase terms are the platform's; a shop does not change them.
_PLATFORM_ONLY_FEATURE_KEYS = frozenset({"terms_buy_reseller_btn"})


def feature_button_subs(*, include_platform: bool) -> list[tuple[str, str, list[Field]]]:
    """Customer button groups of payment, entry and terms, and connection guides."""
    subs = [
        ("btn_pay_methods", "دکمه‌های پرداخت", filter_btn_fields(BTN_PAY_METHODS, include_platform=include_platform)),
        ("btn_entry_terms", "دکمه‌های عضویت و قوانین", [
            field for field in BTN_ENTRY_AND_TERMS
            if include_platform or field[0] not in _PLATFORM_ONLY_FEATURE_KEYS
        ]),
        ("btn_guide_links", "دکمه‌های آموزش اتصال", BTN_GUIDE_LINKS),
    ]
    return [sub for sub in subs if sub[2]]


def shop_only_button_subs() -> list[tuple]:
    """Button labels that exist in shops' bots alone."""
    return [("btn_children", SHOP_ONLY_GROUP, BTN_CHILDREN)]


def shop_button_subs(*, include_platform: bool) -> list[tuple]:
    """Telegram shop-section subsections for button label editing."""
    pairs: list[tuple[str, str, list[Field]]] = [
        ("btn_main", "دکمه‌های منوی اصلی", BTN_MAIN_MENU),
        ("btn_shop_kinds", "دکمه‌های قدم اول خرید", BTN_SHOP_KINDS),
        ("btn_store_extra", "دکمه‌های خرید و مینی‌اپ", BTN_STORE_EXTRA),
        ("btn_wallet_sub", "دکمه‌های کیف پول", BTN_WALLET_SUB),
        ("btn_support_sub", "دکمه‌های پشتیبانی", BTN_SUPPORT_SUB),
        ("btn_loyalty_sub", "دکمه‌های باشگاه", BTN_LOYALTY_SUB),
        ("btn_service", "دکمه‌های سرویس", BTN_SERVICE_ACTIONS),
        ("btn_nav", "دکمه‌های ناوبری", BTN_NAV),
        # The same «منوی اصلی» / «بازگشت» labels, listed again under the admin and reseller panels:
        # they show under every menu, so each audience offers them.
        (ADMIN_NAV_SUB, "دکمه‌های ناوبری", BTN_NAV),
        (RESELLER_NAV_SUB, "دکمه‌های ناوبری", BTN_NAV),
        ("btn_roles", "دکمه‌های نقش‌ها", BTN_ROLES),
        ("btn_adm_ops", "دکمه‌های ادمین — عملیات", BTN_ADMIN_OPS),
        ("btn_adm_sys", "دکمه‌های ادمین — سیستم", BTN_ADMIN_SYS),
        ("btn_adm_pg_sub", "دکمه‌های ادمین — پاسارگارد", BTN_ADMIN_PG),
        ("btn_adm_service_care", "دکمه‌های ادمین — نگهداری سرویس‌ها", BTN_ADMIN_SERVICE_CARE),
        ("btn_adm_pg_more", "دکمه‌های ادمین — هاست، اینباند و ادمین پاسارگارد", BTN_ADMIN_PG_MORE),
        ("btn_adm_people_sub", "دکمه‌های ادمین — کاربران و نمایندگان", BTN_ADMIN_PEOPLE_SUB),
        (ADMIN_HOLD_SUB, "دکمه‌های غیرفعال‌سازی سرویس و حساب", BTN_HOLD),
        ("btn_adm_settings_top", "دکمه‌های ادمین — گروه‌های تنظیمات", BTN_ADMIN_SETTINGS_TOP),
        ("btn_adm_settings_sub", "دکمه‌های ادمین — بخش‌های تنظیمات", BTN_ADMIN_SETTINGS_SUB),
        ("btn_adm_settings_more", "دکمه‌های ادمین — بخش‌های بیشتر تنظیمات", BTN_ADMIN_SETTINGS_MORE),
        ("btn_adm_settings_groups", "دکمه‌های ادمین — ظاهر و دکمه‌ها", BTN_ADMIN_SETTINGS_GROUPS),
        ("btn_adm_backup_sub", "دکمه‌های ادمین — بکاپ", BTN_ADMIN_BACKUP),
        ("btn_adm_broadcast_sub", "دکمه‌های ادمین — پیام همگانی", BTN_ADMIN_BROADCAST),
        ("btn_adm_plans_sub", "دکمه‌های ادمین — پلن‌ها", BTN_ADMIN_PLANS_SUB),
        ("btn_adm_plan_kinds", "دکمه‌های ادمین — نوع پلن نمایندگی", BTN_ADMIN_PLAN_KINDS),
        ("btn_adm_loy_sub", "دکمه‌های ادمین — باشگاه", BTN_ADMIN_LOYALTY_SUB),
        ("btn_adm_mkt_sub", "دکمه‌های ادمین — بازاریابی", BTN_ADMIN_MARKETING_SUB),
        ("btn_adm_rwd_more", "دکمه‌های ادمین — هدیهٔ دعوت و تخفیف‌ها", BTN_ADMIN_REWARDS_MORE),
        ("btn_service_more", "دکمه‌های مدیریت سرویس", BTN_SERVICE_MORE),
        ("btn_service_pause", "دکمه‌های توقف، انتقال و تغییر لینک سرویس", BTN_SERVICE_PAUSE_TRANSFER),
        ("btn_res_groups", "دکمه‌های پنل نماینده — گروه‌ها", BTN_RESELLER_GROUPS),
        ("btn_res_tools", "دکمه‌های پنل نماینده — جستجو، مرکز فرمان و لینک‌ها", BTN_RESELLER_TOOLS),
        ("btn_res_hub", "دکمه‌های پنل نماینده", BTN_RESELLER_HUB),
        ("btn_res_hub_more", "دکمه‌های پنل نماینده — مشتریان و حساب", BTN_RESELLER_HUB_MORE),
        (RESELLER_HOLD_SUB, "دکمه‌های غیرفعال‌سازی سرویس و حساب", BTN_HOLD),
        ("btn_res_hub_extra", "دکمه‌های پنل نماینده — قیمت، کش‌بک و گزارش‌ها", BTN_RESELLER_HUB_EXTRA),
        ("btn_res_marketing", "دکمه‌های پنل نماینده — بازاریابی", BTN_RESELLER_MARKETING),
        ("btn_res_channels_kb", "دکمه‌های کانال‌ها (ادمین و نماینده)", BTN_CHANNELS),
        ("btn_res_plans_sub", "دکمه‌های پلن‌های فروش", BTN_RESELLER_PLANS_SUB),
        ("btn_res_st_sub", "دکمه‌های تنظیمات فروشگاه", BTN_RESELLER_SETTINGS_SUB),
        ("btn_res_st_more", "دکمه‌های تنظیمات فروشگاه — قوانین و ربات", BTN_RESELLER_SETTINGS_MORE),
        ("btn_status", "دکمه‌های وضعیت اتصال", BTN_CONNECTION_STATUS),
    ]
    out: list[tuple] = []
    for sub_id, title, fields in pairs:
        if sub_id in PLATFORM_ONLY_SUBS and not include_platform:
            continue
        filtered = filter_btn_fields(fields, include_platform=include_platform)
        if filtered:
            out.append((sub_id, title, filtered))
    return out


# «متن دکمه‌ها» in the bot settings first asks whose menu: customers, the admin panel or the
# reseller panel; each audience then lists its button groups.
LABEL_AUDIENCES: tuple[tuple[str, str], ...] = (
    ("user", "👤 منوی مشتری"),
    ("admin", "🛠 پنل ادمین"),
    ("reseller", "🤝 پنل نماینده"),
)


def label_audience(sub_id: str) -> str:
    if sub_id.startswith("btn_adm"):
        return "admin"
    if sub_id.startswith("btn_res"):
        return "reseller"
    return "user"


def button_label_subs(*, include_platform: bool) -> list[tuple[str, str, list[Field]]]:
    """Every button-label group of the bot settings (owner-only appearance groups included)."""
    extra = appearance_button_subs() if include_platform else shop_only_button_subs()
    return [*shop_button_subs(include_platform=include_platform), *extra]


def label_subs_for(audience: str, subs: list[tuple[str, str, list[Field]]]) -> list[tuple[str, str, list[Field]]]:
    return [sub for sub in subs if label_audience(sub[0]) == audience]


def all_btn_field_keys(*, include_platform: bool) -> frozenset[str]:
    """Every btn_* label key exposed via shop_button_subs + pay button lists."""
    keys: set[str] = set()
    own = [] if include_platform else shop_only_button_subs()
    for _, _, fields in (*shop_button_subs(include_platform=include_platform), *own):
        keys.update(f[0] for f in fields)
    for group in (
        BTN_PAY_WALLET_DISCOUNT,
        BTN_PAY_CARD,
        BTN_PAY_GATEWAY,
        BTN_PAY_CRYPTO,
        BTN_PAY_STARS,
        BTN_PAY_PSP,
        BTN_PAY_BBC,
        BTN_PAY_CARDPAY,
    ):
        keys.update(
            f[0]
            for f in filter_btn_fields(group, include_platform=include_platform)
        )
    return frozenset(keys)
