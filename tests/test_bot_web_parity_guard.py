"""Every web menu entry and every setting is classified for web/bot parity (docs/BOT_PARITY_MATRIX.md).

Both directions are checked. A new sidebar item, marketing section or bot setting fails here until
it is placed in one of the lists below, with where it lives on the other side or why it stays on one
side; so does a new web setting that the owner bot or the shop bot cannot edit. This keeps a feature
from quietly landing in only the web panel or only the bot. When a gap is closed in the bot, its entry
must leave the gap list, so the lists always describe the code.
"""

from __future__ import annotations

import unittest


from app.services.lucky_wheel_settings import BOT_FIELDS as WHEEL_BOT_FIELDS
from app.bot.handlers import admin_settings, reseller_settings
from app.services import marketing_nav, panel_nav
from app.services.resellers import RESELLER_SETTINGS_TABS, SHOP_SETTINGS_DOMAIN_POST_TABS
from app.services.screen_titles import is_screen_text_key, platform_only_screen_text_keys
from app.services.service_import_config import PLATFORM_ONLY_KEYS as IMPORT_PLATFORM_ONLY_KEYS
from app.services.settings_button_labels import PLATFORM_ONLY_BTN_KEYS, SHOP_ONLY_GROUP
from app.services.users import PLATFORM_ONLY_SETTING_GROUPS, SETTING_GROUPS, TAB_SETTING_GROUPS

# Sidebar item -> where the bot offers it.
NAV_IN_BOT: dict[str, str] = {
    "home": "پنل ادمین › عملیات روزانه › داشبورد",
    "shop_overview": "پنل نماینده › گزارش‌ها › داشبورد",
    "my_subscription": "پنل نماینده › حساب من › تمدید و بسته‌ها",
    "users": "پنل ادمین › افراد › کاربران",
    "customers": "پنل نماینده › مشتریان › مشتریان من",
    "my_resellers": "پنل نماینده › نمایندگان › افزودن نماینده",
    "resellers": "پنل ادمین › افراد › نمایندگان",
    "finance": "سفارش‌ها، رسیدها، لغو سرویس و شکست تحویل در عملیات روزانه",
    "plans": "پنل ادمین › محصول › پلن‌ها؛ پنل نماینده › فروش و پلن‌ها › پلن‌های فروش",
    "tickets": "تیکت‌ها در عملیات روزانه",
    "staff_actions": "گزارش کارکنان (سیستم ادمین، حساب نماینده)",
    "bot_settings": "پنل ادمین › سیستم › تنظیمات",
    "shop_settings": "پنل نماینده › تنظیمات فروشگاه",
    "customer_settings": "پنل ادمین › سیستم › تنظیمات (لینک سریع، محدودیت‌ها، تحویل و سرویس‌های مشتری)",
    "shop_customer_settings": "پنل نماینده › تنظیمات فروشگاه (همان بخش‌های مشتری و سرویس)",
    "pg_overview": "پاسارگارد › نمای کلی",
    "pg_users": "پاسارگارد › کاربران: ساخت، جستجو، فیلتر، ویرایش و عملیات گروهی",
    "pg_nodes": "پاسارگارد › نودها",
    "pg_groups": "پاسارگارد › گروه‌ها",
    "pg_templates": "پاسارگارد › قالب‌ها",
    "pg_hosts": "پاسارگارد › هاست‌ها",
    "pg_inbounds": "پاسارگارد › اینباندها (فقط خواندنی، مانند وب)",
    "pg_roles": "پاسارگارد › نقش‌ها",
    "pg_admins": "پاسارگارد › ادمین‌ها: فهرست، ساخت، ویرایش، ریست مصرف و حذف",
    "inbox": "گزارش‌ها › مرکز اقدام",
}
# Sidebar item -> what the bot has and what it lacks.
NAV_PARTLY_IN_BOT: dict[str, str] = {
    "pg_tickets": "نماینده و مالک در ربات از صف تیکت‌ها؛ کارکنان پاسارگارد (بدون حساب ربات) فقط در وب",
    "outage_support": "مشتری در ربات قطعی را گزارش می‌دهد و مدیر هشدار می‌گیرد؛ جدول گزارش‌ها فقط در وب",
    "service_cleanup": "پیش‌نمایش، مهلت و معافیت در ربات؛ قانون (روزها و هشدارها) فقط در وب",
}
# Sidebar item -> why it stays on the web.
NAV_WEB_ONLY: dict[str, str] = {
    "system_settings": "SSL، دامنه، به‌روزرسانی، بکاپ کامل و وب‌پنل: عملیات سیستمی با فرم و فایل",
    "account": "نام کاربری و رمز ورود به وب",
}

# Marketing section -> where the bot offers it, partly, or why not.
MARKETING_IN_BOT: dict[str, str] = {
    marketing_nav.CLUB: "باشگاه: نمای کلی، ویرایش قوانین، جوایز، سطوح و جوایز چرخ، تنظیمات",
    marketing_nav.CLUB_SETTINGS: "باشگاه › تنظیمات؛ ترتیب دکمه‌های زیرمنو با ویرایشگر صفحه‌های ربات",
    marketing_nav.CLUB_RULES: "باشگاه › ویرایش قوانین",
    marketing_nav.CLUB_REWARDS: "باشگاه › جوایز",
    marketing_nav.CLUB_WHEEL: "باشگاه › جوایز چرخ و تنظیمات چرخ",
    marketing_nav.CLUB_TIERS: "باشگاه › سطوح",
    marketing_nav.CLUB_REFERRAL: "تنظیمات › گروه باشگاه: پاداش و متن‌های دعوت",
    marketing_nav.CASHBACK: "کش‌بک: روشن/خاموش ویژگی و قانون",
    marketing_nav.TRIAL_USERS: "کاربران تست: فهرست و پیام",
    marketing_nav.BROADCAST: "پیام همگانی و تاریخچه",
    marketing_nav.SHOP_BROADCAST: "پیام گروهی فروشگاه",
    marketing_nav.CHANNELS: "کانال‌ها: وصل کردن، پست با دکمه، دکمه روی پست موجود، دکمهٔ خودکار و آمار",
    marketing_nav.SHOP_CHANNELS: "کانال‌های فروشگاه: همان کارها در ربات فروشگاه",
}
MARKETING_PARTLY_IN_BOT: dict[str, str] = {
    marketing_nav.CLUB_TRANSACTIONS: "تغییر دستی امتیاز در کارت مشتری؛ فهرست تراکنش‌ها فقط در وب",
    marketing_nav.GIFT_CODES: "ساخت و روشن/خاموش در ربات مالک و فروشگاه؛ ویرایش و محدودیت پلن و نوع خرید فقط در وب",
    marketing_nav.CAMPAIGNS: "شروع/توقف در ربات مالک و فروشگاه؛ پیام هدفمند تازه از «🎯 مخاطبان هدفمند» در پیام گروهی",
    marketing_nav.DISCOUNTS: "فهرست، ساخت و توقف در ربات؛ ویرایش فقط در وب",
    marketing_nav.FUNNEL: "خلاصهٔ ۷ روزه در ربات؛ نمودار فقط در وب",
    marketing_nav.RANDOM_DISCOUNTS: "ساخت، فهرست و توقف در ربات مالک و فروشگاه؛ محافظت مبلغ و ویرایش فقط در وب",
    marketing_nav.DISCOUNT_RULES: "ساخت، روشن/خاموش و حذف در ربات؛ محدودیت پلن، سقف استفاده و اولویت فقط در وب",
    marketing_nav.REFERRAL_GIFTS: "تنظیمات، هدیهٔ دعوت‌کننده و دعوت‌شده و بررسی هدیه‌ها در ربات؛ گزارش کامل در وب",
}

MARKETING_WEB_ONLY: dict[str, str] = {}

# Owner-bot settings that are not fields of the web settings tabs, and where the web edits them.
WHEEL_KEYS = tuple(key for key, _label, _kind in WHEEL_BOT_FIELDS)

BOT_SETTINGS_OUTSIDE_WEB_TABS: dict[str, str] = {
    **{key: "وب: مالی › مقصدهای پرداخت" for key in (
        "card_holder", "card_number", "crypto_address", "crypto_asset", "crypto_network", "gateway_link", "gateway_name",
    )},
    **{key: "وب: پلن‌ها › پلن دلخواه" for key in (
        "custom_plan_max_days", "custom_plan_max_gb", "custom_plan_min_days", "custom_plan_min_gb",
        "custom_plan_price_per_day", "custom_plan_price_per_gb",
    )},
    # The web keeps several API gateways in psp_gateways; these legacy keys only feed the first one
    # while that list is empty. Both bots edit the list itself too (pge:*).
    **{key: "وب: درگاه‌های API (psp_gateways)؛ فیلدهای درگاه قدیمی" for key in (
        "psp_merchant_id", "psp_pay_url", "psp_provider", "psp_sandbox", "psp_sunpay_request_method",
    )},
    # The web edits each alert threshold as one number with a unit select beside it.
    **{key: "وب: هشدار سرویس کاربر › واحد کنار عدد آستانه" for key in (
        "user_alert_low_traffic_unit", "user_alert_low_time_unit",
    )},
    **{key: "وب: باشگاه › چرخ شانس › تنظیمات" for key in WHEEL_KEYS},
    **{key: "وب: تنظیمات ربات › چیدمان منو › کارت پاک‌سازی چت (فرم اختصاصی)" for key in (
        "chat_cleanup_enabled", "menu_keyboard_persistent", "show_restart_button",
        "record_delete_button", "reviewed_receipt_cleanup",
    )},
    "custom_service_name_enabled": "وب: تنظیمات ربات › قالب نام‌گذاری",
    "miniapp_shops_enabled": "وب: تنظیمات نمایندگی › فروشگاه و نشانی‌ها (فرم اختصاصی)",
    **{key: "وب: تنظیمات نمایندگی › فروشگاه و نشانی‌ها (فرم اختصاصی)" for key in (
        "reseller_panel_base_url", "reseller_pg_panel_base_url",
    )},
    "show_reseller_apply": "وب: تنظیمات نمایندگی › درخواست و ساخت (فرم اختصاصی)",
    "miniapp_notice": "وب: تنظیمات ربات › مینی‌اپ (فرم اختصاصی)",
    **{key: "وب: تنظیمات ربات › هویت ربات (فرم اختصاصی، مستقیم به تلگرام)" for key in (
        "bot_tg_name", "bot_tg_short_description", "bot_tg_description",
    )},
}

# Web settings the bots edit outside the settings field lists, and where.
BOT_OTHER_EDITORS: dict[str, str] = {
    "menu_layout": "تنظیمات › ظاهر منو › چیدمان کیبورد",
    **{key: "پرداخت › کارت، درگاه لینک یا رمزارز › فهرست (ویرایشگر pde:*)" for key in (
        "payment_cards", "payment_gateways", "payment_crypto_wallets",
    )},
    "connection_guides": "تنظیمات › آموزش اتصال (ویرایشگر آموزش‌ها، gde:*)",
    "crypto_asset_rates": "پرداخت › رمزارز › نرخ تبدیل هر ارز (ویرایشگر cre:*)",
    "psp_gateways": "پرداخت › درگاه API › درگاه‌های API (ویرایشگر pge:*، کلیدها پنهان و پیام حاوی کلید پاک می‌شود)",
    "force_join_channel": "ورود و عضویت › کانال اجباری › کانال‌ها (ویرایشگر fje:*)",
    "qr_background": "تنظیمات › تحویل سرویس › QR اشتراک › عکس پس‌زمینه (فرستادن عکس، img:*)",
}

# Web settings that stay on the web for both bots, and why.
WEB_ONLY_SETTINGS: dict[str, str] = {
    "backup_passphrase": "امنیت: بکاپ‌های همین گفتگو را باز می‌کند؛ در تلگرام نوشته نمی‌شود",
    "admin_daily_report_template": "انتخاب‌گر متغیر و پیش‌نمایش گزارش",
    "service_import_paths": "مسیرهای پنل واحد؛ فقط مالک در وب",
    "service_import_admins": "ادمین‌های پنل واحد؛ فقط مالک در وب",
    # From a chat, these would let one stolen Telegram account send every backup and secret away.
    **{key: "امنیت: گیرنده، توکن و .env بکاپ فقط در وب" for key in (
        "backup_include_env_scheduled", "backup_telegram_allow_env", "backup_telegram_custom_bot",
        "backup_telegram_bot_token", "backup_telegram_chat_ids",
    )},
}

# Web settings the owner bot cannot edit yet: open work, shrinking as the bot catches up.
OWNER_BOT_GAPS: dict[str, str] = {}

# Web settings of «/shop-settings» the shop bot cannot edit yet.
SHOP_BOT_GAPS: dict[str, str] = {}


def _marketing_keys() -> set[str]:
    keys: set[str] = set()
    for value in vars(marketing_nav).values():
        sections = value if isinstance(value, tuple) else (value,)
        keys.update(s.key for s in sections if isinstance(s, marketing_nav.MarketingSection))
    return keys


def _web_setting_keys() -> set[str]:
    """What the owner edits on the web; the group of shops' own buttons is left off those pages."""
    return {field[0] for name, fields in SETTING_GROUPS.items() if name != SHOP_ONLY_GROUP for field in fields}


def _edited_by_edit_mode(key: str) -> bool:
    """Menu titles, captions and button colours: «حالت ویرایش منوها» and the colour editor edit them."""
    return is_screen_text_key(key) or key.startswith("btn_style_")


def _shop_web_setting_keys() -> set[str]:
    """Fields a shop edits on the web: «/shop-settings» tabs and the domain forms (payment, loyalty, …).

    The same filters the shop page and save route apply.
    """
    tabs = [tab for tab, _label in RESELLER_SETTINGS_TABS] + sorted(SHOP_SETTINGS_DOMAIN_POST_TABS)
    keys = {
        field[0]
        for tab in tabs
        for name in TAB_SETTING_GROUPS.get(tab, [])
        if name in SETTING_GROUPS and name not in PLATFORM_ONLY_SETTING_GROUPS
        for field in SETTING_GROUPS[name]
    }
    hidden = set(IMPORT_PLATFORM_ONLY_KEYS) | set(PLATFORM_ONLY_BTN_KEYS) | set(platform_only_screen_text_keys())
    return keys - hidden - {"show_reseller_apply"}


def _not_in_bot(web_keys: set[str], bot_fields: set[str]) -> set[str]:
    return {
        key for key in web_keys - bot_fields - set(BOT_OTHER_EDITORS) - set(WEB_ONLY_SETTINGS)
        if not _edited_by_edit_mode(key)
    }


class ParityClassificationTests(unittest.TestCase):
    def assert_classified(self, found: set[str], *groups: dict[str, str]) -> None:
        listed = [key for group in groups for key in group]
        self.assertEqual(len(listed), len(set(listed)), "an entry is listed twice")
        self.assertEqual(found - set(listed), set(), "classify these in tests/test_bot_web_parity_guard.py")
        for group in groups:
            for key, note in group.items():
                self.assertTrue(note.strip(), key)

    def test_every_sidebar_item_is_classified(self) -> None:
        self.assert_classified(set(panel_nav._ALL_SPECS), NAV_IN_BOT, NAV_PARTLY_IN_BOT, NAV_WEB_ONLY)

    def test_every_marketing_section_is_classified(self) -> None:
        self.assert_classified(_marketing_keys(), MARKETING_IN_BOT, MARKETING_PARTLY_IN_BOT, MARKETING_WEB_ONLY)

    def test_every_owner_bot_setting_is_editable_on_the_web(self) -> None:
        outside = set(admin_settings.FIELDS) - _web_setting_keys()
        self.assertEqual(outside - set(BOT_SETTINGS_OUTSIDE_WEB_TABS), set(), "add a web field or classify it")

    def test_every_shop_bot_setting_is_editable_on_the_web(self) -> None:
        outside = set(reseller_settings.FIELDS) - _web_setting_keys() - _shop_web_setting_keys()
        self.assertEqual(outside - set(BOT_SETTINGS_OUTSIDE_WEB_TABS), set(), "add a web field or classify it")

    def test_every_web_setting_is_editable_in_owner_bot_or_classified(self) -> None:
        missing = _not_in_bot(_web_setting_keys(), set(admin_settings.FIELDS))
        self.assertEqual(missing - set(OWNER_BOT_GAPS), set(), "add a bot field, or list it in OWNER_BOT_GAPS")

    def test_every_shop_web_setting_is_editable_in_shop_bot_or_classified(self) -> None:
        missing = _not_in_bot(_shop_web_setting_keys(), set(reseller_settings.FIELDS))
        self.assertEqual(missing - set(SHOP_BOT_GAPS), set(), "add a shop bot field, or list it in SHOP_BOT_GAPS")

    def test_gap_lists_only_name_settings_still_missing(self) -> None:
        self.assertEqual(set(OWNER_BOT_GAPS) & set(admin_settings.FIELDS), set(), "now in the owner bot: drop the gap")
        self.assertEqual(set(SHOP_BOT_GAPS) & set(reseller_settings.FIELDS), set(), "now in the shop bot: drop the gap")
        self.assertEqual(set(OWNER_BOT_GAPS) - _web_setting_keys(), set(), "not a web setting any more")
        self.assertEqual(set(SHOP_BOT_GAPS) - _shop_web_setting_keys(), set(), "not a shop web setting any more")

    def test_web_only_and_gap_lists_do_not_overlap(self) -> None:
        for group in (OWNER_BOT_GAPS, SHOP_BOT_GAPS, BOT_OTHER_EDITORS):
            self.assertEqual(set(group) & set(WEB_ONLY_SETTINGS), set())
        for group in (OWNER_BOT_GAPS, SHOP_BOT_GAPS, WEB_ONLY_SETTINGS, BOT_OTHER_EDITORS):
            for key, note in group.items():
                self.assertTrue(note.strip(), key)
