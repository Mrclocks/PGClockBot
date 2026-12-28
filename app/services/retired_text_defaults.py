"""Default texts shipped by earlier releases, so untouched copies follow the current wording.

Defaults are written to the database on first start. A stored value that still equals an
earlier default was never edited, so it is shown with the current default instead; a value
an admin or shop changed stays as it is. Old button labels also keep matching the button on
keyboards that were sent before the rewording.

Button colours (``btn_style_*``) never belong here: a colour has only four values, so a colour
picked on purpose looks exactly like an untouched old default and would be reset on every read.
A new colour default moves the stored untouched rows once, with a migration.
"""

from __future__ import annotations

from collections.abc import Mapping

RETIRED_TEXT_DEFAULTS: dict[str, tuple[str, ...]] = {
    # The shop settings buttons gained the icons the admin settings buttons have.
    "btn_res_st_shop": ("فروشگاه", "نام و متن‌ها", "🏪 نام و متن‌ها"),
    "btn_res_st_menu": ("منو", "ظاهر منو", "🎨 ظاهر منو"),
    "btn_res_st_pay": ("پرداخت",),
    "btn_res_st_support": ("پشتیبان‌ها", "🎧 پشتیبان‌ها"),
    "btn_res_st_access": ("دسترسی", "تحویل سرویس", "📦 تحویل سرویس"),
    "btn_res_st_limits": ("محدودیت", "ورود و عضویت"),
    "btn_res_st_buy": ("قوانین خرید", "🧾 قوانین خرید"),
    "btn_res_st_notify": ("اعلان‌ها",),
    "btn_res_st_bot": ("ربات", "🤖 ربات"),
    "faq_text": ("❓ حجم تمام شد چه کنم؟\nاز بخش سرویس‌ها → تمدید.\n\n❓ لینک کار نمی‌کند؟\nQR یا لینک را دوباره از سرویس‌های من بگیرید.",),
    "payment_reject_text": ("پرداخت شما رد شد. اگر اشتباهی رخ داده با پشتیبانی در تماس باشید.",),
    # The price lists for sub-representatives gave way to the screen that manages them.
    "btn_res_child_pricing": ("🏷 قیمت زیرمجموعه", "👥 زیرمجموعه‌های من"),
    # The cleanups left the backup screen, and the reseller settings moved to the resellers menu.
    "btn_adm_stg_system": ("🖥 سیستم و نمایندگان",),
    "btn_adm_st_backup": ("💾 بکاپ و نگهداری",),
    "btn_adm_st_resellers": ("🤝 تنظیمات نمایندگان",),
    "screen_title_a_settings_system": ("🖥 سیستم و نمایندگان",),
    "screen_caption_r_reports": ("داشبورد، گزارش مالی، آمار، رفتار کاربران و کار کارکنان.",),
    "btn_adm_users_search": ("🔎 جستجو با آیدی تلگرام",),
    # The audience always included resellers; «عادی» suggested it did not.
    "btn_bc_aud_users": ("👥 کاربران عادی",),
    "btn_adm_hub_product": ("📦 محصول و PG",),
    "btn_adm_res_apps": ("📋 درخواست‌های منتظر",),
    "btn_adm_res_add": ("➕ افزودن دستی",),
    "btn_adm_plans_addons": ("⏱ بسته حجم/زمان",),
    "btn_adm_reports": ("📈 گزارشات", "📈 گزارش‌ها"),
    "btn_res_reports": ("📈 گزارشات", "📈 گزارش‌ها"),
    "screen_caption_r_plans": (
        "ساخت و کاتالوگ از دکمه‌های زیر.\nبرچسب دسته و بسته حجم/زمان از کیبورد — مثل وب‌پنل.",
        "پلن تازه بسازید، یا برچسب دسته و بسته‌های حجم/زمان را مدیریت کنید.",
    ),
    "screen_title_a_users": ("👥 کاربران بات",),
    "screen_title_a_look": ("🎨 ظاهر منوها",),
    "screen_caption_a_look": (
        "«✏️ حالت ویرایش منوها» را بزنید و هر منو را روی خودش عوض کنید: متن، رنگ، ترتیب و چیدمان.",
    ),
    # The PasarGuard menu: sections named after what they list, and one name for the menu itself.
    "btn_adm_hub_server": ("🖥 سرور و اتصال",),
    "btn_pg_search": ("🔎 جستجوی یوزر",),
    "btn_pg_group": ("📁 ساخت گروه",),
    "btn_pg_template": ("📋 ساخت تمپلیت", "📋 تمپلیت‌ها"),
    "btn_pg_admins": ("🛡 ادمین‌های پنل",),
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
    # …and again when every setting got one place: the intermediate screens went and two sections joined.
    "btn_adm_st_shop": ("فروشگاه", "نام و متن‌ها", "🏪 فروشگاه و متن‌ها"),
    "btn_adm_st_menu": ("ظاهر و دکمه‌ها", "ظاهر منو", "🎨 ظاهر منوها"),
    "btn_adm_st_access": ("دسترسی", "تحویل سرویس", "📦 تحویل سرویس"),
    "btn_adm_st_trial": ("🧪 تست و نام‌گذاری",),
    "btn_adm_st_labels": ("متن دکمه‌ها",),
    "btn_adm_st_limits": ("محدودیت", "ورود و عضویت"),
    # The admin panel home became eight task buttons; the settings hub got one button per subject.
    "btn_adm_hub_marketing": ("🎯 بازاریابی",),
    "btn_adm_plans": ("📦 پلن‌ها",),
    "btn_adm_funnel": ("📊 رفتار کاربر",),
    "btn_adm_st_pay": ("پرداخت",),
    "btn_adm_st_support": ("پشتیبان‌ها",),
    "btn_adm_st_buy": ("قوانین خرید", "🛒 خرید و تحویل"),
    "btn_adm_st_notify": ("اعلان‌ها",),
    "screen_title_a_marketing": ("🎯 بازاریابی",),
    "screen_title_a_pg": ("🖥 عملیات پاسارگارد", "🖥 سرور و اتصال"),
    "screen_title_a_plans": ("💎 پلن‌ها",),
    "screen_title_a_backup": ("💾 بکاپ / ریستور", "💾 بکاپ و نگهداری"),
    "screen_caption_a_marketing": ("باشگاه مشتریان، پیام گروهی، کد هدیه و کمپین‌ها.",),
    "screen_caption_a_pg": ("یک بخش را از دکمه‌های زیر انتخاب کنید.", "وضعیت اتصال و عملیات پاسارگارد."),
    "screen_caption_a_plans": (
        "مخاطب یا ابزار کاتالوگ را از دکمه‌های زیر انتخاب کنید.",
        "پلن‌های کاربران، پلن‌های نمایندگان یا یکی از ابزارهای کاتالوگ را انتخاب کنید.",
    ),
    "screen_caption_a_settings": (
        "یک بخش را از دکمه‌های زیر انتخاب کنید.\nظاهر، رنگ، گزارش روزانه → وب‌پنل.",
        "یک بخش را از دکمه‌های زیر انتخاب کنید.\nظاهر، رنگ دکمه‌ها و گزارش روزانه را از وب‌پنل تنظیم کنید.",
    ),
    # The shop panel home became six groups and two direct entries, named like the admin panel.
    "btn_res_dash": ("🏠 خانه نماینده",),
    "btn_res_funnel": ("📊 رفتار کاربر",),
    "screen_caption_r_home": ("یک بخش را از دکمه‌های زیر انتخاب کنید.",),
    "btn_adm_plans_categories": ("🏷 برچسب دسته",),
    "btn_res_plan_categories": ("🏷 برچسب دسته",),
    "screen_caption_r_customers": ("فهرست مشتریان و نمایندگان زیرمجموعه.",),
    "screen_caption_r_account": ("کیف پول، تمدید، بسته‌های حجم/کاربر، گزارش و آمار.",),
    # One name per thing: a plan is what is bought, a usage plan is billed by use.
    "btn_adm_payg_review": ("🧾 بازبینی PAYG",),
    "btn_adm_plans_kind_res_fixed": ("اشتراک ثابت",),
    "btn_adm_plans_kind_res_payg": ("اشتراک PAYG",),
    "btn_svc_reserve": ("📌 رزرو بسته",),
    "btn_res_billing": ("💰 کیف پول PAYG",),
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
