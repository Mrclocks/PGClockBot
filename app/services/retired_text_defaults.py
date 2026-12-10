"""Default texts shipped by earlier releases, so untouched copies follow the current wording.

Defaults are written to the database on first start. A stored value that still equals an
earlier default was never edited, so it is shown with the current default instead; a value
an admin or shop changed stays as it is. Old button labels also keep matching the button on
keyboards that were sent before the rewording.
"""

from __future__ import annotations

from collections.abc import Mapping

# Colors of admin buttons before only the main action of a screen was blue (catalog defaults).
ADMIN_MENU_RETIRED_STYLES: dict[str, tuple[str, ...]] = {
    **{
        f"btn_style_{button_id}": ("success",)
        for button_id in (
            "adm_hub_marketing", "adm_dash", "adm_reports", "adm_orders", "adm_payments", "adm_tickets",
            "adm_outage_reports", "adm_plans", "adm_users", "adm_resellers", "adm_loyalty", "adm_pg", "pg_stats",
        )
    },
    **{
        f"btn_style_{button_id}": ("primary",)
        for button_id in (
            "adm_command_center", "adm_st_panel", "adm_plans_aud_users", "adm_plans_aud_resellers",
            "adm_plans_view", "adm_plans_addons", "pg_create", "pg_group", "pg_template",
        )
    },
    "btn_style_adm_loy_overview": ("success",),
    "btn_style_adm_users_search": ("",),
    "btn_style_adm_st_find": ("",),
    "btn_style_adm_res_search": ("",),
    "btn_style_adm_res_add": ("primary",),
}

# Colors of shop panel buttons before only the main action of a screen was blue (catalog defaults).
SHOP_MENU_RETIRED_STYLES: dict[str, tuple[str, ...]] = {
    "btn_style_res_dash": ("success",),
    "btn_style_res_users": ("success",),
    "btn_style_res_billing": ("success",),
    "btn_style_res_reports": ("success",),
    "btn_style_res_stats": ("success",),
    "btn_style_res_orders": ("success",),
    "btn_style_res_payments": ("success",),
    "btn_style_res_tickets": ("success",),
    "btn_style_res_loyalty": ("success",),
    "btn_style_res_plans": ("primary",),
    "btn_style_res_st_panel": ("primary",),
    "btn_style_res_plan_addons": ("primary",),
    "btn_style_res_buy_gb": ("primary",),
    "btn_style_res_buy_users": ("primary",),
    "btn_style_res_addon_packs": ("primary",),
    "btn_style_res_cashback": ("primary",),
    "btn_style_res_child_pricing": ("primary",),
    "btn_style_res_command_center": ("primary",),
    "btn_style_res_gift_codes": ("primary",),
    "btn_style_res_campaigns": ("primary",),
    "btn_style_res_discounts": ("primary",),
    "btn_style_res_funnel": ("primary",),
    "btn_style_res_grp_customers": ("success",),
    "btn_style_res_grp_account": ("primary",),
}

RETIRED_TEXT_DEFAULTS: dict[str, tuple[str, ...]] = {
    # The shop settings buttons gained the icons the admin settings buttons have.
    "btn_res_st_shop": ("فروشگاه", "نام و متن‌ها"),
    "btn_res_st_menu": ("منو", "ظاهر منو"),
    "btn_res_st_labels": ("متن دکمه‌ها",),
    "btn_res_st_pay": ("پرداخت",),
    "btn_res_st_support": ("پشتیبان‌ها",),
    "btn_res_st_access": ("دسترسی", "تحویل سرویس"),
    "btn_res_st_limits": ("محدودیت", "ورود و عضویت"),
    "btn_res_st_buy": ("قوانین خرید",),
    "btn_res_st_guides": ("آموزش اتصال",),
    "btn_res_st_notify": ("اعلان‌ها",),
    "btn_res_st_bot": ("ربات",),
    "faq_text": ("❓ حجم تمام شد چه کنم؟\nاز بخش سرویس‌ها → تمدید.\n\n❓ لینک کار نمی‌کند؟\nQR یا لینک را دوباره از سرویس‌های من بگیرید.",),
    "payment_reject_text": ("پرداخت شما رد شد. اگر اشتباهی رخ داده با پشتیبانی در تماس باشید.",),
    "btn_adm_users_search": ("🔎 جستجو با آیدی تلگرام",),
    # The audience always included resellers; «عادی» suggested it did not.
    "btn_bc_aud_users": ("👥 کاربران عادی",),
    "btn_adm_hub_product": ("📦 محصول و PG",),
    "btn_adm_res_apps": ("📋 درخواست‌های منتظر",),
    "btn_adm_res_add": ("➕ افزودن دستی",),
    "btn_adm_plans_addons": ("⏱ بسته حجم/زمان",),
    "btn_adm_reports": ("📈 گزارشات", "📈 گزارش‌ها"),
    "btn_res_reports": ("📈 گزارشات", "📈 گزارش‌ها"),
    "screen_caption_r_plans": ("ساخت و کاتالوگ از دکمه‌های زیر.\nبرچسب دسته و بسته حجم/زمان از کیبورد — مثل وب‌پنل.",),
    "screen_title_a_users": ("👥 کاربران بات",),
    "screen_caption_a_home": ("یک گروه را از دکمه‌های زیر انتخاب کنید.",),
    "screen_caption_a_backup": (
        (
            "بکاپ کامل = دیتابیس کل پلتفرم (همه فروشگاه‌ها) + آپلودها + یوزر وب.\n"
            "پیش‌فرض بدون .env است (مثل زمان‌بندی).\n"
            "بکاپ با .env فقط بعد از تأیید امنیتی جداگانه — توکن/اسرار داخل فایل می‌رود.\n"
            "حتی بدون .env، فایل ورود وب‌پنل در بکاپ هست.\n"
            "قبل از ریستور، بکاپ ایمنی خودکار (با .env) ساخته می‌شود."
        ),
    ),
    # The audience moved to the «✍️ پیام جدید» step; the hub caption says what the hub holds now.
    "screen_caption_a_broadcast": ("مخاطب را از دکمه‌های زیر انتخاب کنید:", "مخاطبان پیام را انتخاب کنید:"),
    "screen_caption_a_plans_users": ("فهرست پلن‌ها را با «مشاهده پلن‌ها» ببینید؛ افزودن/کاتالوگ از دکمه‌های زیر.",),
    "screen_caption_a_plans_resellers": ("فهرست پلن‌ها را با «مشاهده پلن‌ها» ببینید؛ افزودن/کاتالوگ از دکمه‌های زیر.",),
    # Settings sections renamed when each section got one subject.
    "btn_adm_st_shop": ("فروشگاه", "نام و متن‌ها"),
    "btn_adm_st_menu": ("ظاهر و دکمه‌ها", "ظاهر منو"),
    "btn_adm_st_access": ("دسترسی", "تحویل سرویس"),
    "btn_adm_st_guides": ("آموزش اتصال",),
    "btn_adm_st_labels": ("متن دکمه‌ها",),
    "btn_adm_st_limits": ("محدودیت", "ورود و عضویت"),
    # The admin panel home became eight task buttons; the settings hub got one button per subject.
    "btn_adm_hub_marketing": ("🎯 بازاریابی",),
    "btn_adm_plans": ("📦 پلن‌ها",),
    "btn_adm_funnel": ("📊 رفتار کاربر",),
    "btn_adm_st_pay": ("پرداخت",),
    "btn_adm_st_support": ("پشتیبان‌ها",),
    "btn_adm_st_buy": ("قوانین خرید",),
    "btn_adm_st_notify": ("اعلان‌ها",),
    "screen_title_a_marketing": ("🎯 بازاریابی",),
    "screen_title_a_pg": ("🖥 عملیات پاسارگارد",),
    "screen_title_a_plans": ("💎 پلن‌ها",),
    "screen_title_a_backup": ("💾 بکاپ / ریستور",),
    "screen_caption_a_marketing": ("باشگاه مشتریان، پیام گروهی، کد هدیه و کمپین‌ها.",),
    "screen_caption_a_pg": ("یک بخش را از دکمه‌های زیر انتخاب کنید.",),
    "screen_caption_a_plans": (
        "مخاطب یا ابزار کاتالوگ را از دکمه‌های زیر انتخاب کنید.",
        "پلن‌های کاربران، پلن‌های نمایندگان یا یکی از ابزارهای کاتالوگ را انتخاب کنید.",
    ),
    "screen_caption_a_settings": (
        "یک بخش را از دکمه‌های زیر انتخاب کنید.\nظاهر، رنگ، گزارش روزانه → وب‌پنل.",
        "یک بخش را از دکمه‌های زیر انتخاب کنید.\nظاهر، رنگ دکمه‌ها و گزارش روزانه را از وب‌پنل تنظیم کنید.",
    ),
    **ADMIN_MENU_RETIRED_STYLES,
    # The shop panel home became six groups and two direct entries, named like the admin panel.
    "btn_res_dash": ("🏠 خانه نماینده",),
    "btn_res_funnel": ("📊 رفتار کاربر",),
    "btn_res_stats": ("📊 آمار",),
    "screen_caption_r_home": ("یک بخش را از دکمه‌های زیر انتخاب کنید.",),
    "screen_caption_r_customers": ("فهرست مشتریان و نمایندگان زیرمجموعه.",),
    "screen_caption_r_account": ("کیف پول، تمدید، بسته‌های حجم/کاربر، گزارش و آمار.",),
    **SHOP_MENU_RETIRED_STYLES,
}


def refresh_retired_defaults(settings: dict[str, str], defaults: Mapping[str, str]) -> dict[str, str]:
    """Replace each stored value that is still an earlier default with the current default."""
    for key, previous in RETIRED_TEXT_DEFAULTS.items():
        if key in defaults and settings.get(key) in previous:
            settings[key] = defaults[key]
    return settings


def retired_labels(key: str) -> tuple[str, ...]:
    """Earlier default labels of a button, still accepted from keyboards sent before."""
    return RETIRED_TEXT_DEFAULTS.get(key, ())
