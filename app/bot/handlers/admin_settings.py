"""Admin settings — Telegram-native nested menus (short screens, clear path)."""

from __future__ import annotations

import html
import inspect
from typing import Any
from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.auth import bot_admin_settings_in_flow, is_platform_admin as _is_admin
from app.bot.auth import require_bot_owner
from app.bot.nav_input import UNLIMITED_ANSWER, delete_user_message, finish_text_step
from app.bot.reply_keyboards import customer_menu_order
from app.bot.secret_fields import SECRET, is_secret, secret_prompt, secret_state
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, Plan
from app.services.admin_home_summary import payments_blocked
from app.services.referral_reward_settings import REFERRAL_REWARD_BOT_FIELDS
from app.services.notifications import NOTIFY_PREFS, PLATFORM_NOTIFY_PREFS
from app.services.pasarguard import get_pg
from app.services.support_contacts import (
    delete_support_contact,
    get_support_contacts,
    support_chat_url,
    upsert_support_contact,
)
from app.bot.entry_gate import ENTRY_APPROVAL_BOT_FIELDS, ENTRY_APPROVAL_SUB, ENTRY_APPROVAL_SUB_TITLE
from app.services.bot_appearance import PROFILE_TEXT_FIELDS, update_bot_profile_text
from app.services.receipt_fingerprints import normalize_dup_policy
from app.services.button_icons import PREMIUM_ICON_HINT, split_label_and_icon
from app.services.rich_text import pack_setting_from_message
from app.services.setup_wizard import current_setup_values
from app.services.users import (
    get_all_settings,
    get_setting,
    normalize_force_join_channel_value,
    on,
    set_setting,
)
from app.services.miniapp_branding import NOTICE_SETTING as MINIAPP_NOTICE
from app.services.miniapp_shop import PLATFORM_SWITCH as MINIAPP_SHOPS_SWITCH, set_platform_shop_miniapps
from app.services.representative_settings import APPLY_ITEM, APPLY_KEY, apply_is_shown, save_apply_switch
from app.services.reseller_bots import schedule_shop_menu_sync
from app.bot.admin_menu import admin_appearance_keyboard
from app.bot.admin_menu_entries import APPEARANCE_CALLBACK, LEGACY_GROUP_SECTIONS
from app.bot.backup_entry import BACKUP_PANEL_CALLBACK
from app.services.gateway_enable_checks import GATEWAY_ENABLE_CHECKS, GATEWAY_SETUP_HELP
from app.services.service_import_config import (
    KEY_ENABLED as IMPORT_KEY_ENABLED,
    KEY_MAX_PER_USER as IMPORT_KEY_MAX_PER_USER,
    KEY_MODE as IMPORT_KEY_MODE,
    KEY_OFFER_HIDE_BUTTON as IMPORT_KEY_OFFER_HIDE_BUTTON,
    KEY_PLACEMENT as IMPORT_KEY_PLACEMENT,
)
from app.services.chat_cleanup_config import BOT_FIELDS as CHAT_CLEANUP_BOT_FIELDS, GROUP_TITLE as CHAT_CLEANUP_GROUP
from app.services.user_errors import domain_error_text
from app.services.main_menu_items import ALWAYS_SHOWN, ITEM_LABELS, menu_items, set_menu_item_shown
from app.services.screen_editor import EditorActor
from app.services.setting_value_preview import value_preview
from app.services.settings_button_labels import button_label_subs, feature_button_subs
from app.services.customer_notice_texts import CLEANUP_BOT_FIELDS, STAFF_ACTION_BOT_FIELDS
from app.services.settings_message_texts import (
    CONNECTION_STATUS_CUSTOMER_TEXTS,
    MESSAGE_TEXT_SUBS,
    PROFILE_BOT_FIELDS,
)
from app.services.qrcode_gen import QR_SIZE_KEY
from app.services.bot_setting_values import (
    NUMBER_BOUNDS,
    NUMBER_UNLIMITED_VALUES,
    SELECT_OPTIONS,
    UNLIMITED_LABEL,
    VALUE_NORMALIZERS,
    ONLY_ONE_CHOICE,
    has_single_choice,
    number_quick_answers,
    next_select_value,
    number_range_hint,
    parse_bounded_int,
    parse_number_setting,
    select_label,
    text_quick_answers,
    text_template_hint,
    wants_default_text,
)
from app.services.trust_settings import BOT_FIELDS as TRUST_BOT_FIELDS
from app.services.deposit_settings import BOT_FIELDS as DEPOSIT_BOT_FIELDS
from app.services.receipt_mode import BOT_FIELDS as RECEIPT_MODE_BOT_FIELDS
from app.services.receipt_risk import BOT_FIELDS as RECEIPT_RISK_BOT_FIELDS
from app.services.service_cancellation_settings import BOT_FIELDS as SERVICE_CANCEL_BOT_FIELDS, GROUP_TITLE as SERVICE_CANCEL_GROUP
from app.services.lucky_wheel_settings import BOT_FIELDS as WHEEL_BOT_FIELDS, GROUP_TITLE as WHEEL_GROUP
from app.services.ticket_rules import BOT_FIELDS as TICKET_RULES_BOT_FIELDS, GROUP_TITLE as TICKET_RULES_GROUP
from app.services.rich_screens import BOT_FIELDS as RICH_SCREENS_BOT_FIELDS, GROUP_TITLE as RICH_SCREENS_GROUP
from app.services.service_emergency_settings import GROUP_TITLE as SERVICE_EMERGENCY_GROUP, OWNER_BOT_FIELDS as SERVICE_EMERGENCY_OWNER_BOT_FIELDS
from app.services.service_freeze_settings import BOT_FIELDS as SERVICE_FREEZE_BOT_FIELDS, GROUP_TITLE as SERVICE_FREEZE_GROUP
from app.services.service_transfer_settings import (
    BOT_FIELDS as SERVICE_TRANSFER_BOT_FIELDS,
    GROUP_TITLE as SERVICE_TRANSFER_GROUP,
)
from app.services.date_display import BOT_FIELDS as DATE_DISPLAY_BOT_FIELDS, GROUP_TITLE as DATE_DISPLAY_GROUP
from app.services.service_link_reset_settings import (
    BOT_FIELDS as SERVICE_LINK_RESET_BOT_FIELDS,
    GROUP_TITLE as SERVICE_LINK_RESET_GROUP,
)
from app.services.payg_settings import ALERTS_GROUP as PAYG_ALERTS_GROUP, BOT_FIELDS as PAYG_NOTICE_BOT_FIELDS, CREDIT_GROUP as PAYG_CREDIT_GROUP
from app.services.representative_addresses import ADDRESS_NORMALIZERS, BOT_FIELDS as ADDRESS_BOT_FIELDS, DEFAULT_LABEL
from app.services.representative_plan_fields import BOT_FIELDS as REPRESENTATIVE_PLAN_BOT_FIELDS
from app.services.plan_change_settings import BOT_FIELDS as PLAN_CHANGE_BOT_FIELDS
from app.services.renewal_category_settings import (
    BOT_FIELDS as RENEWAL_CATEGORY_BOT_FIELDS,
    GROUP_TITLE as RENEWAL_CATEGORY_GROUP,
)
from app.services.renewal_suggestion_settings import BOT_FIELDS as SUGGESTION_BOT_FIELDS
from app.services.service_reservation_settings import (
    BOT_FIELDS as SERVICE_RESERVATION_BOT_FIELDS,
    GROUP_TITLE as SERVICE_RESERVATION_GROUP,
)
from app.services.settings_operation_fields import (
    AUTO_APPROVE_AFTER_FIELDS,
    AUTO_RENEW_FIELDS,
    CARD_FIELDS,
    CRYPTO_RATE_FIELDS,
    CRYPTO_WALLET_FIELDS,
    LINK_GATEWAY_FIELDS,
    OPERATIONS_FIELDS,
    RESELLER_CAPACITY_FIELDS,
    PG_LINK_HEALTH_FIELDS,
    PSP_FIELDS,
    RECEIPT_MATCH_FIELDS,
    SALES_STATE_FIELDS,
    STARS_FIELDS,
    TRIAL_MIN_AGE_FIELD,
    USAGE_ALERT_FIELDS,
    WALLET_TOPUP_FIELDS,
)
from app.services import bot_feedback_texts as feedback
from app.services.screen_titles import screen_caption, screen_heading, with_caption
from app.bot.handlers.guide_editor import GUIDES_SECTION
from app.bot.handlers.bot_images_bot import image_rows
from app.bot.handlers.force_join_editor import channel_list_rows
from app.bot.handlers.payment_destinations_editor import destination_list_rows
from app.bot.handlers.receipt_reason_editor import reason_list_rows
from app.bot.handlers.representative_capacity_bot import capacity_rows
from app.bot.payment_list_entries import sub_entry_callback
from app.bot.settings_groups import back_from_section
from app.bot.plan_scope_picker import (
    FIELD_KIND as PLAN_SCOPE_KIND,
    picker_markup as plan_picker_markup,
    picker_text as plan_picker_text,
    scope_button as plan_scope_button,
)
from app.services.plan_scope import plan_choices, toggle_plan_scope
from app.bot.handlers.settings_labels import (
    LABELS_SECTION,
    labels_audience_panel,
    labels_home_panel,
    support_sub_rows,
    resolve_sub,
    sub_back,
)
from app.bot.handlers.guide_editor import entry_button as guides_entry_button
from app.bot.handlers.faq_editor import entry_button as faq_entry_button


def _hub_markup(ui: dict[str, str]) -> InlineKeyboardMarkup:
    # nav_inline imports this package's helpers; defer to avoid an import cycle.
    from app.bot.nav_inline import admin_settings_hub_keyboard

    return admin_settings_hub_keyboard(ui)


async def _silent_settings_cancel(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
) -> None:
    """Cancel typed settings input without a «لغو شد.» bubble: back to the screen it came from."""
    text, markup = await _cancel_panel(session, state)
    await finish_text_step(message, state, text=text, inline=markup)
    await state.clear()
    await _keep_settings_nav(state)
    await delete_user_message(message)


async def _cancel_panel(session: AsyncSession, state: FSMContext) -> Panel:
    """The screen a settings prompt was opened from (``edit_loc``), or the hub when unknown."""
    loc = (await state.get_data()).get("edit_loc")
    panel = await _settings_location_panel(session, tuple(loc) if loc else None)
    if panel is None:
        ui = await get_all_settings(session)
        panel = (_settings_hub_text(ui), _hub_markup(ui))
    return panel


async def reopen_settings_location(
    message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext, **_kw: Any
) -> None:
    """Inline «انصراف» (and typed, through ``try_legacy_cancel``) of any settings prompt."""
    # nav_inline imports this package's helpers; defer to avoid an import cycle.
    from app.bot.nav_inline import present_nav_panel

    text, markup = await _cancel_panel(session, state)
    await state.clear()
    await _keep_settings_nav(state)
    await present_nav_panel(message, text=text, inline=markup, state=state)

Panel = tuple[str, InlineKeyboardMarkup]

router = Router(name="admin_settings")


async def _ensure_settings_actor(
    *,
    session: AsyncSession | None,
    db_user: BotUser | None,
    callback: CallbackQuery | None = None,
    message: Message | None = None,
    state: FSMContext | None = None,
    is_reseller_bot: bool = False,
) -> bool:
    """Owner gate for settings handlers.

    Inside owner-gated reply navigation (``NAV_ADMIN_SETTINGS``), skip the
    redundant Principal re-check that false-denied the real Owner. Outside that
    flow, enforce the same Owner gate as other admin routers.
    """
    event = callback or message
    if (
        event is not None
        and state is not None
        and await bot_admin_settings_in_flow(event, {"state": state, "db_user": db_user})
    ):
        if not _is_admin(db_user):
            text = feedback.NOT_ADMIN
            if callback is not None:
                await callback.answer(text, show_alert=True)
            elif message is not None:
                await message.answer(text)
            return False
        return True
    return await require_bot_owner(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        callback=callback,
        message=message,
    )


def settings_actor_required(fn):
    """Apply ``_ensure_settings_actor`` before settings router handlers."""
    sig = inspect.signature(fn)

    async def wrapper(*args, **kwargs):
        bound = sig.bind_partial(*args, **kwargs)
        a = bound.arguments
        if not await _ensure_settings_actor(
            session=a.get("session"),
            db_user=a.get("db_user"),
            callback=a.get("callback"),
            message=a.get("message"),
            state=a.get("state"),
            is_reseller_bot=bool(a.get("is_reseller_bot", False)),
        ):
            return None
        call_kwargs = {k: v for k, v in kwargs.items() if k in sig.parameters}
        return await fn(*args, **call_kwargs)

    wrapper.__signature__ = sig
    wrapper.__name__ = getattr(fn, "__name__", "wrapper")
    wrapper.__doc__ = fn.__doc__
    wrapper.__module__ = fn.__module__
    wrapper.__qualname__ = getattr(fn, "__qualname__", wrapper.__name__)
    return wrapper

# ---------------------------------------------------------------------------
# Navigation tree: hub → section → (optional subsection) → fields
# Keep ≤6–8 buttons per screen. Short labels. No decorative/noop rows.
# ---------------------------------------------------------------------------

# field: (key, short_label, kind)  kind = toggle|text|textarea|number|select
Field = tuple[str, str, str]


APPEARANCE_SECTION = "menu"
MESSAGES_SECTION = "texts"
TRIAL_SECTION = "trial"
RESELLERS_SECTION = "resellers"
# Sections that were folded into others; buttons on older messages open the new place.
LEGACY_SECTIONS: dict[str, str] = {"service": TRIAL_SECTION}
SECTION_HINT_FALLBACK = "زیر‌بخش را انتخاب کنید:"

SECTIONS: dict[str, dict] = {
    # One subject per section and every setting in one place only. Section and sub ids stay stable
    # (or resolve through ``resolve_sub``) so buttons on older messages keep working. Button texts
    # live only under «متن دکمه‌ها» (LABELS_SECTION); the menu editor changes them on the menus too.
    "shop": {
        "title": "فروشگاه و ربات",
        "hint": "نام فروشگاه، پیام خوش‌آمد، پروفایل ربات و مینی‌اپ.",
        "subs": [
            ("identity", "نام و خوش‌آمد", [
                ("shop_title", "نام فروشگاه", "text"),
                ("welcome_text", "پیام /start", "textarea"),
            ]),
            ("profile", "پروفایل تلگرام ربات", PROFILE_BOT_FIELDS),
            # The brand colour stays on the web (it has a preview).
            ("miniapp", "مینی‌اپ", [(MINIAPP_NOTICE, "اطلاعیهٔ صفحهٔ خانه", "text")]),
        ],
    },
    MESSAGES_SECTION: {
        "title": "متن پیام‌ها",
        "hint": "متن پیام‌هایی که ربات برای مشتری می‌فرستد.",
        "subs": [
            ("texts", "متن‌های ضروری", [
                ("purchase_success_text", "موفقیت خرید", "textarea"),
                ("payment_reject_text", "رد پرداخت", "textarea"),
            ]),
            # The same place as on the web: the table look sits with the message texts.
            ("rich", RICH_SCREENS_GROUP, RICH_SCREENS_BOT_FIELDS),
            *MESSAGE_TEXT_SUBS,
            ("status_texts", "متن‌های وضعیت اتصال", [
                *CONNECTION_STATUS_CUSTOMER_TEXTS,
                ("connection_status_admin_title", "عنوان مدیریت وضعیت اتصال", "text"),
                ("connection_status_account_prompt", "تنظیم کاربر تست", "textarea"),
                ("connection_status_name_prompt", "دریافت نام عمومی هاست", "text"),
                ("connection_status_order_prompt", "دریافت ترتیب هاست", "text"),
            ]),
            ("staff_notices", "متن اعلان کار روی سرویس", STAFF_ACTION_BOT_FIELDS),
            ("cleanup_notices", "متن اعلان پاکسازی سرویس", CLEANUP_BOT_FIELDS),
        ],
    },
    # «🎨 ظاهر و دکمه‌ها» (APPEARANCE_CALLBACK) lists these subs beside the menu editor and the
    # button colours and texts; the section itself opens that screen.
    "menu": {
        "title": "ظاهر و دکمه‌ها",
        # Opens the appearance hub (admin_appearance_keyboard), not a plain list of subsections.
        "kind": "appearance",
        "back": APPEARANCE_CALLBACK,
        "subs": [
            ("order", "منوی اصلی: نمایش و ترتیب", "menu_order"),
            ("layout", "چیدمان کیبورد", "menu_layout"),
            ("dates", DATE_DISPLAY_GROUP, DATE_DISPLAY_BOT_FIELDS),
            ("chat", CHAT_CLEANUP_GROUP, list(CHAT_CLEANUP_BOT_FIELDS)),
            ("editor", "حالت ویرایش منوها", [
                ("screen_editor_enabled", "ویرایش منوها از داخل ربات", "toggle"),
            ]),
        ],
    },
    LABELS_SECTION: {
        "title": "متن دکمه‌ها",
        "back": APPEARANCE_CALLBACK,
        "kind": "labels",
        "subs": [*button_label_subs(include_platform=True), *feature_button_subs(include_platform=True)],
    },
    "pay": {
        "title": "پرداخت",
        "hint": "روش‌های پرداخت، کارت و درگاه‌ها، تأیید خودکار و شارژ کیف پول.",
        "subs": [
            ("methods", "روش‌های فعال", [
                ("pay_wallet_enabled", "کیف پول", "toggle"),
                ("pay_card_enabled", "کارت به کارت", "toggle"),
                ("pay_card_auto_enabled", "تأیید خودکار کارت به کارت", "toggle"),
                ("pay_gateway_enabled", "درگاه لینک", "toggle"),
                ("pay_psp_enabled", "درگاه API", "toggle"),
                ("pay_bbc_enabled", "بزن به کارت (bezanbecard.ir)", "toggle"),
                ("pay_cardpay_enabled", "CardPay (سلف‌هاست)", "toggle"),
                ("pay_crypto_enabled", "رمزارز", "toggle"),
                ("pay_stars_enabled", "استارز", "toggle"),
            ]),
            ("card", "کارت به کارت", list(CARD_FIELDS)),
            ("gateway", "درگاه لینک", list(LINK_GATEWAY_FIELDS)),
            ("psp", "درگاه API", list(PSP_FIELDS)),
            ("bbc", "بزن به کارت", [
                ("bbc_api_key", "کلید API (bezanbecard.ir)", SECRET),
                ("bbc_pay_text", "راهنمای مشتری", "textarea"),
            ]),
            ("cardpay", "CardPay", [
                ("cardpay_base_url", "آدرس CardPay", "text"),
                ("cardpay_api_key", "Public key", SECRET),
                ("cardpay_api_secret", "Secret", SECRET),
                ("cardpay_bank_card_id", "شناسهٔ کارت مقصد (اختیاری)", "text"),
                ("cardpay_pay_text", "راهنمای مشتری", "textarea"),
            ]),
            ("crypto", "رمزارز", [*CRYPTO_WALLET_FIELDS, *CRYPTO_RATE_FIELDS]),
            ("stars", "استارز", list(STARS_FIELDS)),
            ("auto_after", "تأیید خودکار", [
                ("auto_approve_payments", "تأیید خودکار رسید", "toggle"),
                *AUTO_APPROVE_AFTER_FIELDS,
            ]),
            ("card_auto", "تأیید خودکار کارت به کارت", [
                ("card_auto_provider", "ارائه‌دهنده", "text"),
                ("card_auto_webhook_secret", "رمز وب‌هوک", SECRET),
                ("card_auto_hint_text", "راهنما", "textarea"),
            ]),
            ("wallet_topup", "شارژ کیف پول", WALLET_TOPUP_FIELDS),
        ],
    },
    "buy": {
        "title": "خرید",
        "hint": "فروش، قوانین خرید، بررسی رسید، نام سرویس و پلن دلخواه.",
        "subs": [
            ("sales", "وضعیت فروش", SALES_STATE_FIELDS),
            ("terms_buy", "قوانین خرید", [
                ("terms_buy_user_enabled", "قوانین خرید کاربر", "toggle"),
                ("terms_buy_user_text", "متن قوانین خرید کاربر", "textarea"),
                ("terms_buy_user_reaccept", "پذیرش دوباره بعد از تغییر متن", "toggle"),
            ]),
            ("purchase_contact", "شماره تماس خرید", [
                ("purchase_require_contact", "شماره تماس اجباری", "toggle"),
            ]),
            ("receipt_dup", "بررسی رسید", [
                *RECEIPT_MODE_BOT_FIELDS,
                ("receipt_dup_policy", "رسید تکراری", "select"),
                *DEPOSIT_BOT_FIELDS,
                *RECEIPT_RISK_BOT_FIELDS,
                *TRUST_BOT_FIELDS,
                *RECEIPT_MATCH_FIELDS,
            ]),
            ("naming", "نام‌گذاری سرویس", [
                ("custom_service_name_enabled", "نام دلخواه سرویس", "toggle"),
                ("pg_username_prefix", "پیشوند نام در پاسارگارد", "text"),
                ("pg_username_suffix", "پسوند نام در پاسارگارد", "text"),
                ("pg_username_pattern", "الگوی نام در پاسارگارد", "text"),
            ]),
            ("custom", "پلن دلخواه", "custom"),
        ],
    },
    TRIAL_SECTION: {
        "title": "اکانت تست",
        "hint": "اکانت تست رایگان و شرط دریافت آن.",
        "subs": [
            ("trial", "پلن تست", "trial"),
            ("trial_gate", "شرایط دریافت تست", [
                ("trial_require_contact", "تأیید شماره تماس", "toggle"),
                ("trial_require_iran_phone", "فقط شماره ایران", "toggle"),
                TRIAL_MIN_AGE_FIELD,
            ]),
        ],
    },
    "access": {
        "title": "امکانات سرویس مشتری",
        "hint": "کارهایی که مشتری خودش روی سرویسش انجام می‌دهد.",
        "subs": [
            ("qr", "QR و لینک اشتراک", [
                ("qr_enabled", "ارسال خودکار QR", "toggle"),
                ("show_sub_link_in_text", "لینک در کپشن", "toggle"),
                ("qr_caption", "کپشن QR", "textarea"),
                (QR_SIZE_KEY, "اندازه QR", "select"),
            ]),
            # Allowed paths and panel admins describe the one panel and stay on the web.
            ("import", "افزودن سرویس قبلی", [
                (IMPORT_KEY_ENABLED, "افزودن سرویس قبلی توسط مشتری", "toggle"),
                (IMPORT_KEY_MODE, "روش پذیرش", "select"),
                (IMPORT_KEY_MAX_PER_USER, "سقف سرویس هر مشتری", "number"),
                (IMPORT_KEY_PLACEMENT, "محل دکمهٔ اتصال اشتراک", "select"),
                (IMPORT_KEY_OFFER_HIDE_BUTTON, "دکمهٔ «نمایش نده» در پیام ورودی", "toggle"),
            ]),
            ("auto_renew", "تمدید خودکار سرویس", AUTO_RENEW_FIELDS),
            ("renewcat", RENEWAL_CATEGORY_GROUP, [*RENEWAL_CATEGORY_BOT_FIELDS, *PLAN_CHANGE_BOT_FIELDS, *SUGGESTION_BOT_FIELDS]),
            ("freeze", SERVICE_FREEZE_GROUP, SERVICE_FREEZE_BOT_FIELDS),
            ("emergency", SERVICE_EMERGENCY_GROUP, SERVICE_EMERGENCY_OWNER_BOT_FIELDS),
            ("transfer", SERVICE_TRANSFER_GROUP, SERVICE_TRANSFER_BOT_FIELDS),
            ("reserve", SERVICE_RESERVATION_GROUP, SERVICE_RESERVATION_BOT_FIELDS),
            ("linkreset", SERVICE_LINK_RESET_GROUP, SERVICE_LINK_RESET_BOT_FIELDS),
            ("svccancel", SERVICE_CANCEL_GROUP, SERVICE_CANCEL_BOT_FIELDS),
        ],
    },
    # The wheel uses the same keys as the web club page; prizes and the club menu order stay on the web.
    "loyalty": {
        "title": "باشگاه و دعوت",
        "hint": "چرخ شانس، دعوت دوستان و کد تخفیف.",
        "subs": [
            ("wheel", WHEEL_GROUP, WHEEL_BOT_FIELDS),
            ("invite", "دعوت دوستان", [
                ("referral_text", "متن دعوت", "textarea"),
                ("referral_bonus", "پاداش دعوت", "number"),
                *REFERRAL_REWARD_BOT_FIELDS,
            ]),
            ("discount", "کد تخفیف", [("pay_discount_enabled", "کد تخفیف هنگام پرداخت", "toggle")]),
        ],
    },
    "limits": {
        "title": "ورود و عضویت",
        "hint": "شرط ورود به ربات: کانال، قوانین، معرف و تأیید کاربر.",
        "subs": [
            ("force", "کانال اجباری", [
                ("force_join_enabled", "فعال", "toggle"),
                ("force_join_msg", "متن پیام عضویت", "textarea"),
            ]),
            ("terms", "قوانین ورود", [
                ("terms_entry_enabled", "نمایش قوانین ورود", "toggle"),
                ("terms_entry_text", "متن قوانین ورود", "textarea"),
                ("terms_entry_reaccept", "پذیرش دوباره بعد از تغییر متن", "toggle"),
            ]),
            ("referral", "معرف اجباری", [
                ("referral_required", "معرف اجباری", "toggle"),
                ("referral_required_text", "پیام دریافت معرف", "textarea"),
            ]),
            (ENTRY_APPROVAL_SUB, ENTRY_APPROVAL_SUB_TITLE, list(ENTRY_APPROVAL_BOT_FIELDS)),
        ],
    },
    "support": {
        "title": "پشتیبانی و آموزش",
        "kind": "supports",
        # Same parts as the web support modal: contacts (the panel itself), text, ticket rules;
        # the connection guides open from the same screen.
        "subs": [
            ("suptext", "متن پشتیبانی", [
                ("support_text", "متن پشتیبانی", "textarea"),
                ("ticket_reminder_hours", "یادآوری تیکت بی‌پاسخ (ساعت)", "number"),
            ]),
            ("tkrules", TICKET_RULES_GROUP, TICKET_RULES_BOT_FIELDS),
        ],
    },
    # Only the guide editor's entry is left here; its button texts moved to «متن دکمه‌ها».
    "guides": {
        "title": "آموزش اتصال",
        "hint": "آموزش‌های اتصال که مشتری در ربات می‌بیند.",
        "back": "adm:st:sec:support",
        "subs": [],
    },
    "notify": {
        "title": "اعلان‌ها",
        "kind": "notify",
        # Opened from the notify screen; the report text and metrics stay on the web (placeholder picker).
        "subs": [
            ("daily", "گزارش روزانه", [
                ("admin_daily_report_enabled", "ارسال گزارش روزانه", "toggle"),
                ("subordinate_report_enabled", "گزارش نمایندگان زیرمجموعه", "toggle"),
                ("finance_monthly_report_enabled", "گزارش ماهانهٔ مالی (اکسل)", "toggle"),
                ("admin_daily_report_hour", "ساعت ارسال (۰ تا ۲۳، به وقت تهران)", "number"),
            ]),
            ("usage_alerts", "هشدار سرویس کاربر", USAGE_ALERT_FIELDS),
            ("operations", "گزارش و عملیات", OPERATIONS_FIELDS),
            ("pg_link", "سلامت ارتباط پاسارگارد", PG_LINK_HEALTH_FIELDS),
        ],
    },
    RESELLERS_SECTION: {
        "title": "تنظیمات نمایندگان",
        "hint": "درخواست و ساخت، پلن و تمدید، پلن مصرفی، فروشگاه و نشانی‌ها.",
        "subs": [
            # The groups of the web's «تنظیمات نمایندگی», in its order.
            ("request", "درخواست نمایندگی", [(APPLY_KEY, "نمایش درخواست نمایندگی", "toggle")]),
            ("resterms", "قوانین خرید نماینده", [
                ("terms_buy_reseller_enabled", "قوانین خرید نماینده", "toggle"),
                ("terms_buy_reseller_text", "متن قوانین خرید نماینده", "textarea"),
                ("terms_buy_reseller_reaccept", "پذیرش دوباره بعد از تغییر متن", "toggle"),
            ]),
            ("shopname", "نام نماینده", [
                ("shop_username_prefix", "پیشوند نام نماینده", "text"),
                ("shop_username_suffix", "پسوند نام نماینده", "text"),
            ]),
            ("capacity", "پلن و تمدید", [*REPRESENTATIVE_PLAN_BOT_FIELDS, *RESELLER_CAPACITY_FIELDS]),
            ("payg", "پلن مصرفی", [
                ("billing_enabled", "فعال‌سازی پلن مصرفی", "toggle"),
                ("billing_low_balance", "حداقل موجودی (تومان)", "number"),
                ("billing_usage_on_credit", "ثبت مصرف از خط اعتبار", "toggle"),
                ("billing_tick_minutes", "بازه شارژ خودکار (دقیقه)", "number"),
            ]),
            ("payg_alerts", PAYG_ALERTS_GROUP, PAYG_NOTICE_BOT_FIELDS),
            ("payg_credit", PAYG_CREDIT_GROUP, [
                ("credit_due_days", "مهلت پرداخت صورت‌حساب (روز)", "number"),
                ("credit_block_create_days", "بستن ساخت کاربر (روز بعد از سررسید)", "number"),
                ("credit_block_changes_days", "بستن تمدید و تغییر (روز بعد از سررسید)", "number"),
                ("credit_block_days", "مسدودسازی کامل (روز بعد از سررسید)", "number"),
            ]),
            ("miniapp_shops", "فروشگاه و نشانی‌ها", [
                (MINIAPP_SHOPS_SWITCH, "مینی‌اپ فروشگاه نمایندگان", "toggle"),
                *ADDRESS_BOT_FIELDS,
            ]),
        ],
    },
    # Opened from the backup panel, not the settings hub. Recipients, the backup bot token and the
    # .env switches stay on the web: from a chat they would let one stolen account send every secret away.
    "backup": {
        "title": "تنظیمات بکاپ",
        "hint": "بکاپ زمان‌بندی‌شده و ارسال آن به تلگرام.",
        "back": BACKUP_PANEL_CALLBACK,
        "subs": [
            ("schedule", "بکاپ زمان‌بندی", [
                ("backup_schedule_enabled", "بکاپ خودکار شبانه", "toggle"),
                ("backup_schedule_hour", "ساعت بکاپ (۰ تا ۲۳، UTC)", "number"),
                ("backup_keep_count", "تعداد بکاپ نگه‌داشته‌شده", "select"),
            ]),
            ("telegram", "ارسال بکاپ به تلگرام", [
                ("backup_telegram_enabled", "ارسال بکاپ به گیرنده‌های وب‌پنل", "toggle"),
            ]),
        ],
    },
}

# Settings hub order (and of the reply keyboard's settings buttons).
HUB_ORDER = [
    "menu", "shop", MESSAGES_SECTION, "pay", "buy", TRIAL_SECTION, "access", "loyalty", "limits", "support",
    "notify", RESELLERS_SECTION,
]


CUSTOM_PRICE: list[Field] = [
    ("custom_plan_price_per_gb", "قیمت هر گیگ", "number"),
    ("custom_plan_price_per_day", "قیمت هر روز", "number"),
    ("custom_plan_min_gb", "حداقل گیگ", "number"),
    ("custom_plan_max_gb", "حداکثر گیگ", "number"),
    ("custom_plan_min_days", "حداقل روز", "number"),
    ("custom_plan_max_days", "حداکثر روز", "number"),
]



class SettingsStates(StatesGroup):
    edit_value = State()
    support_title = State()
    support_telegram = State()
    trial_name = State()
    trial_days = State()
    trial_gb = State()


def _field_lookup() -> dict[str, Field]:
    out: dict[str, Field] = {}
    for sec in SECTIONS.values():
        for sub in sec.get("subs") or []:
            if isinstance(sub[2], list):
                for f in sub[2]:
                    out[f[0]] = f
    for f in CUSTOM_PRICE:
        out[f[0]] = f
    return out


FIELDS = _field_lookup()

# Number bounds and choice values are shared with the shop bot (app/services/bot_setting_values.py).
SELECT_CYCLE_OPTIONS = SELECT_OPTIONS
NUMBER_INT_RANGES = NUMBER_BOUNDS

# Texts saved through their service rule instead of rich-text packing (shared with the shop bot).
TEXT_NORMALIZERS = VALUE_NORMALIZERS

NOTIFY_KEYS: frozenset[str] = frozenset(key for key, *_ in NOTIFY_PREFS)

# Extra toggles rendered outside SECTIONS field lists
EXTRA_TOGGLE_KEYS: frozenset[str] = frozenset(
    {
        "custom_plan_enabled",
        "trial_enabled",
        "trial_require_contact",
        "trial_require_iran_phone",
    }
) | NOTIFY_KEYS


def _is_toggleable_setting_key(key: str) -> bool:
    """True for keys the adm:st:tog handler may flip."""
    if key in EXTRA_TOGGLE_KEYS:
        return True
    meta = FIELDS.get(key)
    return bool(meta and meta[2] == "toggle")


_number_range_hint = number_range_hint
_parse_number_setting = parse_number_setting
_parse_bounded_int = parse_bounded_int


def _preview(value: str | None, *, limit: int = 120) -> str:
    from app.services.rich_text import rich_plain_text

    text = rich_plain_text(value).strip()
    if not text:
        return "—"
    if len(text) > limit:
        return text[: limit - 1] + "…"
    return text


def _back_row(callback_data: str, ui: dict | None = None) -> list[InlineKeyboardButton]:
    return [kb.back_button(ui, callback_data)]


def _kb(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ----- render helpers -----


def _settings_hub_text(ui: dict[str, str] | None) -> str:
    return with_caption(screen_heading(ui, "a.settings"), screen_caption(ui, "a.settings"))


async def _render_hub(
    callback: CallbackQuery,
    session: AsyncSession | None = None,
    *,
    refresh_keyboard: bool = False,
) -> None:
    """Back to the modern settings hub (section buttons + web panel)."""
    _ = refresh_keyboard  # lasting KB is restored on cancel/save only
    if not callback.message:
        return
    from app.bot.nav_inline import admin_settings_hub_keyboard

    ui = await get_all_settings(session) if session is not None else {}
    await safe_edit_text(
        callback.message,
        _settings_hub_text(ui),
        reply_markup=admin_settings_hub_keyboard(ui, payment_warning=payments_blocked(ui)),
    )


async def _render_appearance(callback: CallbackQuery, session: AsyncSession) -> None:
    # Local import: admin_menu_nav reaches this module through reply_nav.
    from app.bot.handlers.admin_menu_nav import settings_group_text

    ui = await get_all_settings(session)
    if callback.message:
        await safe_edit_text(
            callback.message, settings_group_text(ui, "a.look"), reply_markup=admin_appearance_keyboard(ui)
        )


async def _render_section(callback: CallbackQuery, session: AsyncSession, sec_id: str) -> None:
    sec_id = LEGACY_SECTIONS.get(sec_id, sec_id)
    if sec_id == APPEARANCE_SECTION:
        await _render_appearance(callback, session)
        return
    sec = SECTIONS.get(sec_id)
    if not sec:
        await _render_hub(callback, session)
        return

    if sec.get("kind") == "supports":
        await _render_supports(callback, session)
        return
    if sec.get("kind") == "notify":
        await _render_notify(callback, session)
        return
    if sec.get("kind") == "labels":
        text, markup = labels_home_panel("adm", sec["subs"], back=sec["back"])
        if callback.message:
            await safe_edit_text(callback.message, text, reply_markup=markup)
        return

    rows = kb.pack_long_list(
        [
            InlineKeyboardButton(text=sub[1], callback_data=sub_entry_callback("adm", sec_id, sub[0]))
            for sub in sec.get("subs") or []
        ]
    )
    if sec_id == GUIDES_SECTION:
        rows.append([guides_entry_button(for_reseller=False)])
    rows.append(_back_row(sec.get("back") or back_from_section(sec_id)))
    if callback.message:
        await callback.message.edit_text(
            _section_heading(sec),
            reply_markup=_kb(rows),
        )


def _section_heading(sec: dict) -> str:
    """The section title and the one line saying what it holds."""
    return f"⚙️ <b>{sec['title']}</b>\n{sec.get('hint') or SECTION_HINT_FALLBACK}"


_select_label = select_label


def _field_button(ui: dict, key: str, label: str, kind: str) -> InlineKeyboardButton:
    if kind == PLAN_SCOPE_KIND:
        return plan_scope_button("adm:st", key, label, ui.get(key))
    if kind == "toggle":
        shown = APPLY_ITEM in customer_menu_order(ui) if key == APPLY_KEY else on(ui.get(key))
        mark = "✅" if shown else "⬜️"
        return InlineKeyboardButton(text=f"{mark} {label}", callback_data=f"adm:st:tog:{key}")
    if kind == "select":
        current = _select_label(key, ui.get(key))
        return InlineKeyboardButton(
            text=f"{label}: {current}",
            callback_data=f"adm:st:sel:{key}",
        )
    raw = ui.get(key) or (DEFAULT_LABEL if key in ADDRESS_NORMALIZERS else "")
    shown = secret_state(raw) if is_secret(kind) else value_preview(raw, is_number=kind == "number")
    return InlineKeyboardButton(text=f"✏️ {label}: {shown}", callback_data=f"adm:st:edit:{key}")


def _gateway_fields_intro(sub_id: str, title: str) -> str | None:
    """The setup guide above a card-to-card gateway's fields, or None for other sections."""
    help_html = GATEWAY_SETUP_HELP.get(sub_id)
    if help_html is None:
        return None
    return f"<b>{title}</b>\n\n{help_html}\n\nبرای تغییر، روی مورد بزنید."


async def _render_fields(
    callback: CallbackQuery,
    session: AsyncSession,
    *,
    title: str,
    fields: list[Field],
    back_cb: str,
    extra_rows: list[list[InlineKeyboardButton]] | None = None,
    intro: str | None = None,
) -> None:
    ui = await get_all_settings(session)
    rows = kb.pack_long_list([_field_button(ui, k, lab, kind) for k, lab, kind in fields])
    if extra_rows:
        rows.extend(extra_rows)
    rows.append(_back_row(back_cb))
    if callback.message:
        body = intro or f"<b>{title}</b>\nبرای تغییر، روی مورد بزنید."
        await callback.message.edit_text(
            body,
            reply_markup=_kb(rows),
        )


async def _render_sub(callback: CallbackQuery, session: AsyncSession, sec_id: str, sub_id: str) -> None:
    found = resolve_sub(SECTIONS, sec_id, sub_id)
    if found is None:
        await _render_section(callback, session, sec_id)
        return
    sec_id, sub = found
    sub_id, title, payload = sub
    back = sub_back("adm", sec_id, sub_id)

    if payload == "menu_layout":
        ui = await get_all_settings(session)
        layout = ui.get("menu_layout") or "compact"
        label = "فشرده (جفتی)" if layout == "compact" else "کلاسیک (تکی)"
        rows = [
            [InlineKeyboardButton(text=f"حالت: {label}", callback_data="adm:st:menu:layout")],
            _back_row(back),
        ]
        if callback.message:
            await callback.message.edit_text(
                "<b>چیدمان منو</b>\nروی دکمه بزنید تا عوض شود.",
                reply_markup=_kb(rows),
            )
        return
    if payload == "menu_order":
        await _render_menu_order(callback, session, back)
        return
    if payload == "trial":
        await _render_trial(callback, session)
        return
    if payload == "custom":
        ui = await get_all_settings(session)
        extra = [
            [
                InlineKeyboardButton(
                    text=f"{'✅' if on(ui.get('custom_plan_enabled')) else '⬜️'} فعال در فروشگاه",
                    callback_data="adm:st:tog:custom_plan_enabled",
                )
            ],
            [InlineKeyboardButton(text="اتصال پاسارگارد", callback_data="adm:custom")],
        ]
        await _render_fields(
            callback,
            session,
            title=title,
            fields=CUSTOM_PRICE,
            back_cb=back,
            extra_rows=extra,
        )
    if isinstance(payload, list):
        intro = _gateway_fields_intro(sub_id, title)
        await _render_fields(
            callback,
            session,
            title=title,
            fields=payload,
            back_cb=back,
            extra_rows=[
                *destination_list_rows(sec_id, sub_id, for_reseller=False),
                *reason_list_rows(sec_id, sub_id, for_reseller=False),
                *channel_list_rows(sec_id, sub_id, for_reseller=False),
                *image_rows(sec_id, sub_id, for_reseller=False),
                *capacity_rows(sec_id, sub_id),
            ],
            intro=intro,
        )
        return
    await _render_section(callback, session, sec_id)


async def _render_menu_order(callback: CallbackQuery, session: AsyncSession, back: str) -> None:
    """The main menu's buttons: shown ones in their order with ⬆️/⬇️, then the hidden ones.

    A tap on a button shows or hides it (the same rule as «👁 نمایش و پنهان» in the menu editor).
    """
    from app.bot.keyboards import DEFAULT_MENU_ORDER, _menu_order

    ui = await get_all_settings(session)
    order = _menu_order(ui)
    items = menu_items(order, DEFAULT_MENU_ORDER, for_shop=False)
    shown = {item.key for item in items if item.shown}
    rows: list[list[InlineKeyboardButton]] = []
    for index, key in enumerate(order):
        if key == ALWAYS_SHOWN:
            label = InlineKeyboardButton(text=f"🔒 {ITEM_LABELS[key]}", callback_data="adm:st:noop")
        elif key in shown:
            label = InlineKeyboardButton(text=f"✅ {ITEM_LABELS.get(key, key)}", callback_data=f"adm:st:menu:vis:{key}:0")
        else:
            continue
        row = [label]
        if index > 0:
            row.append(InlineKeyboardButton(text="⬆️", callback_data=f"adm:st:menu:up:{index}"))
        if index < len(order) - 1:
            row.append(InlineKeyboardButton(text="⬇️", callback_data=f"adm:st:menu:dn:{index}"))
        rows.append(row)
    rows.extend(
        [InlineKeyboardButton(text=f"⬜️ {item.label}", callback_data=f"adm:st:menu:vis:{item.key}:1")]
        for item in items
        if not item.shown
    )
    rows.append(_back_row(back))
    if callback.message:
        await callback.message.edit_text(
            "<b>🏠 منوی اصلی: نمایش و ترتیب</b>\n"
            "روی هر دکمه بزنید تا نمایش داده شود (✅) یا پنهان شود (⬜️)؛ با فلش‌ها ترتیبش عوض می‌شود. "
            "«خرید» همیشه نمایش داده می‌شود (🔒).\n"
            "منوی اصلی ادمین و مشتری یکی است.",
            reply_markup=_kb(rows),
        )


async def _render_supports(callback: CallbackQuery, session: AsyncSession) -> None:
    if callback.message:
        text, markup = await _supports_panel(session)
        await callback.message.edit_text(text, reply_markup=markup)


async def _supports_panel(session: AsyncSession) -> Panel:
    contacts = await get_support_contacts(session)
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="➕ پشتیبان جدید", callback_data="adm:st:sup:add")]
    ]
    for c in contacts[:12]:
        mark = "✅" if c.get("enabled", True) else "⏸"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{mark} {c['title']}"[:40],
                    callback_data=f"adm:st:sup:v:{c['id']}",
                )
            ]
        )
    if not contacts:
        rows.append([InlineKeyboardButton(text="لیست خالی است", callback_data="adm:st:noop")])
    rows.extend(support_sub_rows("adm"))
    rows.append([faq_entry_button(for_reseller=False), guides_entry_button(for_reseller=False)])
    rows.append(_back_row(back_from_section("support")))
    return (
        "🎧 <b>پشتیبان‌ها</b>\n"
        "۱ نفر → دکمه پشتیبانی مستقیم به چت می‌رود\n"
        "چند نفر → لیست انتخاب برای کاربر",
        _kb(rows),
    )


async def _render_notify(callback: CallbackQuery, session: AsyncSession) -> None:
    ui = await get_all_settings(session)
    rows = kb.pack_long_list(
        [
            InlineKeyboardButton(
                text=f"{'✅' if on(ui.get(key, default)) else '⬜️'} {title}", callback_data=f"adm:st:tog:{key}"
            )
            for key, title, _, default in PLATFORM_NOTIFY_PREFS
        ]
    )
    rows.extend(
        [InlineKeyboardButton(text=title, callback_data=f"adm:st:sub:notify:{sub_id}")]
        for sub_id, title, _fields in SECTIONS["notify"]["subs"]
    )
    rows.append(_back_row("adm:st:hub"))
    if callback.message:
        await callback.message.edit_text(
            "🔔 <b>اعلان‌های ادمین اصلی</b>\n"
            "روشن/خاموش کنید (مستقل از نمایندگان):",
            reply_markup=_kb(rows),
        )


async def _render_trial(callback: CallbackQuery, session: AsyncSession) -> None:
    if callback.message:
        text, markup = await _trial_panel(session)
        await callback.message.edit_text(text, reply_markup=markup)


async def _trial_panel(session: AsyncSession) -> Panel:
    result = await session.execute(
        select(Plan).where(Plan.is_trial.is_(True), Plan.owner_reseller_id.is_(None))
    )
    trial = result.scalar_one_or_none()
    ui = await get_all_settings(session)
    if trial:
        gb = f"{trial.data_limit_gb:g} گیگ" if trial.data_limit_gb is not None else "نامحدود"
        if trial.pg_template_id:
            link = f"قالب #{trial.pg_template_id}"
        elif trial.pg_group_ids:
            link = f"گروه {trial.pg_group_ids}"
        else:
            link = "بدون اتصال"
        body = (
            f"نام: <b>{trial.name}</b>\n"
            f"مدت: {trial.duration_days} روز · حجم: {gb}\n"
            f"اتصال: {link}"
        )
    else:
        body = feedback.NOT_CREATED_YET
    rows = [
        [
            InlineKeyboardButton(
                text=f"{'✅' if on(ui.get('trial_enabled')) else '⬜️'} نمایش در فروشگاه",
                callback_data="adm:st:tog:trial_enabled",
            )
        ],
        [InlineKeyboardButton(text="نام", callback_data="adm:st:trial:name")],
        [InlineKeyboardButton(text="مدت (روز)", callback_data="adm:st:trial:days")],
        [InlineKeyboardButton(text="حجم (گیگ)", callback_data="adm:st:trial:gb")],
        [InlineKeyboardButton(text="قالب پاسارگارد", callback_data="adm:st:trial:tpl")],
        [InlineKeyboardButton(text="گروه پاسارگارد", callback_data="adm:st:trial:grp")],
        _back_row("adm:plans:kind:users:trial"),
    ]
    return f"🧪 <b>پلن تست</b>\n\n{body}", _kb(rows)


def _owner_screen_for_key(key: str) -> tuple[str, str] | None:
    """Return (sec_id, sub_id) that owns this key for re-render after toggle/edit."""
    if key.startswith("notify_"):
        return ("notify", "")
    if key == "menu_layout":
        return ("menu", "layout")
    if key == "trial_enabled":
        return (TRIAL_SECTION, "trial")
    if key.startswith("custom_plan_"):
        return ("buy", "custom")
    # Prefer exact field ownership (e.g. show_sub_link_in_text under access/qr)
    for sec_id, sec in SECTIONS.items():
        for sub in sec.get("subs") or []:
            payload = sub[2]
            if isinstance(payload, list) and any(f[0] == key for f in payload):
                return (sec_id, sub[0])
    # Legacy menu visibility flags (show_shop, …) — reorder screen
    if key.startswith("show_"):
        return ("menu", "order")
    return None


async def _rerender_after_key(callback: CallbackQuery, session: AsyncSession, key: str) -> None:
    loc = _owner_screen_for_key(key)
    if not loc:
        await _render_hub(callback, session)
        return
    sec_id, sub_id = loc
    if sec_id == "notify" and not sub_id:
        await _render_notify(callback, session)
    elif not sub_id:
        await _render_section(callback, session, sec_id)
    else:
        await _render_sub(callback, session, sec_id, sub_id)


async def _keep_settings_nav(state: FSMContext | None) -> None:
    """After FSM clear, stay inside Settings so adm:st:* callbacks keep working."""
    if state is None:
        return
    from app.bot import menu_nav as nav

    await nav.set_nav_level(state, nav.NAV_ADMIN_SETTINGS, push=False)


async def _fields_panel(
    session: AsyncSession,
    *,
    title: str,
    fields: list[Field],
    back_cb: str,
    extra_rows: list[list[InlineKeyboardButton]] | None = None,
    intro: str | None = None,
) -> Panel:
    ui = await get_all_settings(session)
    rows = kb.pack_long_list([_field_button(ui, k, lab, kind) for k, lab, kind in fields])
    if extra_rows:
        rows.extend(extra_rows)
    rows.append(_back_row(back_cb))
    body = intro or f"<b>{title}</b>\nبرای تغییر، روی مورد بزنید."
    return body, _kb(rows)


async def _settings_location_panel(
    session: AsyncSession,
    loc: tuple[str, str] | None,
) -> Panel | None:
    """Panel of the subsection the operator was editing, to show in place."""
    if not loc:
        return None
    sec_id, sub_id = loc
    sec_id = LEGACY_SECTIONS.get(sec_id, sec_id)
    if sec_id == "support":
        # The supports list, or one support's card (sub_id is its id).
        return await (_support_view_panel(session, sub_id) if sub_id else _supports_panel(session))
    if sec_id == "notify":
        ui = await get_all_settings(session)
        rows: list[list[InlineKeyboardButton]] = []
        for key, title, _, default in PLATFORM_NOTIFY_PREFS:
            mark = "✅" if on(ui.get(key, default)) else "⬜️"
            rows.append(
                [InlineKeyboardButton(text=f"{mark} {title}", callback_data=f"adm:st:tog:{key}")]
            )
        rows.append(_back_row("adm:st:hub"))
        return (
            "🔔 <b>اعلان‌های ادمین اصلی</b>\n"
            "روشن/خاموش کنید (مستقل از نمایندگان):",
            _kb(rows),
        )
    if not sub_id:
        sec = SECTIONS.get(sec_id)
        if not sec:
            return None
        if sec.get("kind") == "labels":
            return labels_home_panel("adm", sec["subs"], back=sec["back"])
        rows: list[list[InlineKeyboardButton]] = []
        for sub in sec.get("subs") or []:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=sub[1],
                        callback_data=sub_entry_callback("adm", sec_id, sub[0]),
                    )
                ]
            )
        rows.append(_back_row(sec.get("back") or back_from_section(sec_id)))
        return _section_heading(sec), _kb(rows)

    found = resolve_sub(SECTIONS, sec_id, sub_id)
    if found is None:
        return None
    sec_id, (sub_id, title, payload) = found
    back = sub_back("adm", sec_id, sub_id)
    if payload == "trial":
        return await _trial_panel(session)
    if payload == "custom":
        ui = await get_all_settings(session)
        extra = [
            [
                InlineKeyboardButton(
                    text=f"{'✅' if on(ui.get('custom_plan_enabled')) else '⬜️'} فعال در فروشگاه",
                    callback_data="adm:st:tog:custom_plan_enabled",
                )
            ],
            [InlineKeyboardButton(text="اتصال پاسارگارد", callback_data="adm:custom")],
        ]
        return await _fields_panel(
            session,
            title=title,
            fields=CUSTOM_PRICE,
            back_cb=back,
            extra_rows=extra,
        )
    if isinstance(payload, list):
        intro = _gateway_fields_intro(sub_id, title)
        return await _fields_panel(
            session,
            title=title,
            fields=payload,
            back_cb=back,
            extra_rows=[
                *destination_list_rows(sec_id, sub_id, for_reseller=False),
                *reason_list_rows(sec_id, sub_id, for_reseller=False),
                *channel_list_rows(sec_id, sub_id, for_reseller=False),
                *image_rows(sec_id, sub_id, for_reseller=False),
                *capacity_rows(sec_id, sub_id),
            ],
            intro=intro,
        )
    # menu_layout / menu_order — one Back into that sub (callback still works with nav kept)
    return (
        f"<b>{title}</b>",
        _kb([[kb.back_button(None, f"adm:st:sub:{sec_id}:{sub_id}")]]),
    )


async def _finish_settings_text_edit(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    *,
    loc: tuple[str, str] | None,
    note: str = feedback.SAVED_WITH_ICON,
) -> None:
    """Turn the input prompt into the subsection panel (same bubble) with a save note."""
    panel = await _settings_location_panel(session, loc)
    if panel is None:
        hub_ui = await get_all_settings(session)
        panel = (_settings_hub_text(hub_ui), _hub_markup(hub_ui))
    text, markup = panel
    await finish_text_step(message, state, text=f"{note}\n\n{text}", inline=markup)
    await state.clear()
    await _keep_settings_nav(state)
    await delete_user_message(message)


# ----- callbacks: navigation -----


@router.callback_query(F.data == "adm:st:noop")
async def settings_noop(callback: CallbackQuery):
    await callback.answer()


@router.callback_query(F.data.in_({"adm:settings", "adm:st:hub"}))
async def settings_hub(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
    is_reseller_bot: bool = False,
):
    """Inline «⬅️ بازگشت» from a settings subsection.

    This is navigation (pop back to the hub), not an Owner gate. The operator
    is already inside Settings; showing «دسترسی مالک سیستم لازم است» here
    traps them. Hub text is not sensitive; the reply keyboard is already shown.
    """
    _ = (db_user, is_reseller_bot)
    await callback.answer()
    if state is not None:
        from app.bot import menu_nav as nav

        await nav.set_nav_level(state, nav.NAV_ADMIN_SETTINGS, push=False)
    await _render_hub(callback, session, refresh_keyboard=False)


@settings_actor_required
@router.callback_query(F.data.startswith("adm:st:sec:"))
async def settings_section(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    sec_id = callback.data.split(":")[-1]
    await callback.answer()
    await _render_section(callback, session, sec_id)


@settings_actor_required
@router.callback_query(F.data.in_(LEGACY_GROUP_SECTIONS.keys()))
async def settings_legacy_group(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
):
    """«🛒 خرید و تحویل» and «🎧 پشتیبانی و آموزش» on older messages: open the section they became."""
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    await callback.answer()
    await _render_section(callback, session, LEGACY_GROUP_SECTIONS[callback.data])


@settings_actor_required
@router.callback_query(F.data.startswith("adm:st:sub:"))
async def settings_sub(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    # adm:st:sub:{sec}:{sub}
    parts = callback.data.split(":")
    sec_id, sub_id = parts[3], parts[4]
    await callback.answer()
    await _render_sub(callback, session, sec_id, sub_id)


@settings_actor_required
@router.callback_query(F.data.startswith("adm:st:lab:"))
async def settings_labels_audience(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    panel = labels_audience_panel("adm", callback.data.rsplit(":", 1)[-1], SECTIONS[LABELS_SECTION]["subs"])
    if panel is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    await callback.answer()
    if callback.message:
        await safe_edit_text(callback.message, panel[0], reply_markup=panel[1])


# ----- toggle / edit -----


@settings_actor_required
@router.callback_query(F.data.startswith("adm:st:tog:"))
async def settings_toggle(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    key = callback.data.split(":", 3)[-1]
    if not _is_toggleable_setting_key(key):
        await callback.answer("کلید نامعتبر", show_alert=True)
        return
    refusal = await _flip_setting(session, key)
    if refusal:
        await callback.answer(refusal, show_alert=True)
        return
    await callback.answer(feedback.SAVED)
    await _rerender_after_key(callback, session, key)


async def _flip_setting(session: AsyncSession, key: str) -> str | None:
    """Flip one switch, with the checks and side effects the web save of the same switch has.

    Returns the reason when the switch may not be turned on (nothing is saved then).
    """
    new_on = not (await apply_is_shown(session) if key == APPLY_KEY else on(await get_setting(session, key)))
    if new_on and key in GATEWAY_ENABLE_CHECKS:
        refusal = await GATEWAY_ENABLE_CHECKS[key](session, {key: "1"}, reseller_id=None)
        if refusal:
            return refusal
    if key == MINIAPP_SHOPS_SWITCH:
        if await set_platform_shop_miniapps(session, enabled=new_on):
            # Shop bots' «Open» buttons appear or go away with the switch, as after the web save.
            schedule_shop_menu_sync()
        return None
    if key == APPLY_KEY:
        await save_apply_switch(session, shown=new_on, catalog=kb.DEFAULT_MENU_ORDER, show_flags=kb.sync_show_flags_for_order)
        return None
    await set_setting(session, key, "1" if new_on else "0")
    if key == "trial_enabled":
        trial = (await session.execute(select(Plan).where(Plan.is_trial.is_(True), Plan.owner_reseller_id.is_(None)))).scalar_one_or_none()
        if trial:
            trial.is_active = new_on
            await session.commit()
    return None


def _plan_scope_meta(key: str) -> tuple | None:
    meta = FIELDS.get(key)
    return meta if meta is not None and meta[2] == PLAN_SCOPE_KIND else None


async def _show_plan_picker(callback: CallbackQuery, session: AsyncSession, key: str) -> None:
    loc = _owner_screen_for_key(key)
    back = f"adm:st:sub:{loc[0]}:{loc[1]}" if loc else "adm:st:hub"
    markup = plan_picker_markup("adm:st", key, await get_setting(session, key), await plan_choices(session, None), back)
    if callback.message:
        await safe_edit_text(callback.message, plan_picker_text(FIELDS[key][1]), reply_markup=markup)


@settings_actor_required
@router.callback_query(F.data.startswith("adm:st:plo:"))
async def settings_plan_scope_open(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    key = callback.data.split(":", 3)[-1]
    if not _is_admin(db_user) or _plan_scope_meta(key) is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    await callback.answer()
    await _show_plan_picker(callback, session, key)


@settings_actor_required
@router.callback_query(F.data.regexp(r"^adm:st:pls:[a-z_]{1,48}:(all|\d{1,10})$"))
async def settings_plan_scope_toggle(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    _, _, _, key, choice = callback.data.split(":")
    if not _is_admin(db_user) or _plan_scope_meta(key) is None:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    own = [c.plan_id for c in await plan_choices(session, None)]
    try:
        value = toggle_plan_scope(await get_setting(session, key), choice, own)
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await set_setting(session, key, value)
    await callback.answer(feedback.SAVED)
    await _show_plan_picker(callback, session, key)


@settings_actor_required
@router.callback_query(F.data.startswith("adm:st:sel:"))
async def settings_select_cycle(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    key = callback.data.split(":", 3)[-1]
    options = SELECT_CYCLE_OPTIONS.get(key)
    meta = FIELDS.get(key)
    if not options or meta is None or meta[2] != "select":
        await callback.answer("کلید نامعتبر", show_alert=True)
        return
    if has_single_choice(key):
        await callback.answer(ONLY_ONE_CHOICE, show_alert=True)
        return
    nxt = next_select_value(key, await get_setting(session, key))
    await set_setting(session, key, nxt)
    await callback.answer(feedback.SAVED)
    await _rerender_after_key(callback, session, key)


@settings_actor_required
@router.callback_query(F.data.startswith("adm:st:edit:"))
async def settings_edit_ask(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    key = callback.data.split(":", 3)[-1]
    if key not in FIELDS:
        await callback.answer("کلید نامعتبر", show_alert=True)
        return
    meta = FIELDS.get(key)
    label = meta[1] if meta else key
    kind = meta[2] if meta else "text"
    if kind == "select":
        await callback.answer("این مورد را از روی دکمه عوض کنید", show_alert=True)
        return
    cur = await get_setting(session, key)
    cur = UNLIMITED_LABEL if cur and cur == NUMBER_UNLIMITED_VALUES.get(key) else cur
    loc = _owner_screen_for_key(key)
    await callback.answer()
    await state.update_data(edit_key=key, edit_loc=loc)
    if kind == "number" and key in NUMBER_INT_RANGES:
        hint = _number_range_hint(key)
    elif kind == "number":
        hint = "عدد بفرستید."
    else:
        hint = feedback.ENTER_NEW_TEXT
    from app.services.rich_text import is_button_label_key, keeps_premium_emoji

    if is_button_label_key(key):
        hint += (
            "\n<i>ایموجی پریمیوم به‌عنوان آیکن دکمه "
            "(icon_custom_emoji_id) ذخیره می‌شود.</i>"
        )
    elif keeps_premium_emoji(key):
        hint += "\n<i>ایموجی پریمیوم در متن پیام حفظ می‌شود.</i>"
    template_hint = text_template_hint(key)
    if template_hint:
        hint += "\n" + template_hint
    from app.bot.nav_input import QuickAnswer, ask_text

    prompt = (
        secret_prompt(label, cur)
        if is_secret(kind)
        else f"<b>{label}</b>\nفعلی:\n<code>{html.escape(_preview(cur))}</code>\n\n{hint}"
    )
    await ask_text(
        callback,
        state,
        prompt=prompt,
        cancel_code="adm_set",
        fsm_state=SettingsStates.edit_value,
        edit=True,
        quick=tuple(QuickAnswer(*answer) for answer in (number_quick_answers(key) if kind == "number" else text_quick_answers(key))),
    )


def _owner_setting_value(key: str, kind: str, text: str, message: Message) -> str:
    """The stored form of a typed owner setting; ``ValueError`` carries the message to show."""
    if is_secret(kind):
        return text
    if kind == "number":
        return _parse_number_setting(key, text)
    if wants_default_text(key, text):
        return ""
    if key in TEXT_NORMALIZERS:
        try:
            return TEXT_NORMALIZERS[key](text)
        except ValueError as exc:
            raise ValueError(domain_error_text(exc)) from exc
    if key == "force_join_channel":
        return normalize_force_join_channel_value(text)
    if key == "receipt_dup_policy":
        return normalize_dup_policy(text)
    return pack_setting_from_message(key, message)


async def _store_owner_setting(session: AsyncSession, key: str, value: str) -> None:
    """Save one owner setting; the bot's Telegram profile texts are pushed to Telegram first."""
    if key in PROFILE_TEXT_FIELDS:
        token = current_setup_values().get("BOT_TOKEN")
        await update_bot_profile_text(session, token=token, key=key, value=value, reseller_id=None)
        return
    await set_setting(session, key, value)


@settings_actor_required
@router.message(SettingsStates.edit_value)
async def settings_edit_save(
    message: Message, state: FSMContext, session: AsyncSession, db_user: BotUser
):
    if not _is_admin(db_user):
        await state.clear()
        await message.answer(feedback.NOT_ADMIN)
        return
    data = await state.get_data()
    key = data.get("edit_key")
    loc = data.get("edit_loc")
    text = (message.text or "").strip()
    if kb.is_cancel_text(text) or not key:
        if kb.is_cancel_text(text):
            from app.bot.nav_input import try_legacy_cancel

            if await try_legacy_cancel(message, state, session, db_user):
                return
        await _silent_settings_cancel(message, state, session, db_user)
        return
    meta = FIELDS.get(key)
    kind = meta[2] if meta else "text"
    if is_secret(kind):
        await delete_user_message(message)
    try:
        await _store_owner_setting(session, key, _owner_setting_value(key, kind, text, message))
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await _finish_settings_text_edit(message, state, session, db_user, loc=loc)


@settings_actor_required
@router.callback_query(F.data == "adm:st:menu:layout")
async def menu_layout_toggle(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    cur = await get_setting(session, "menu_layout") or "compact"
    await set_setting(session, "menu_layout", "compact" if cur == "classic" else "classic")
    await callback.answer(feedback.SAVED)
    await _render_sub(callback, session, "menu", "layout")


@settings_actor_required
@router.callback_query(F.data.regexp(r"^adm:st:menu:vis:[a-z_]{1,24}:[01]$"))
async def menu_item_visibility(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    from app.bot.keyboards import DEFAULT_MENU_ORDER, _menu_order, sync_show_flags_for_order

    *_prefix, key, shown = callback.data.split(":")
    try:
        await set_menu_item_shown(
            session,
            EditorActor(user_id=int(db_user.id), shop_id=None),
            key=key,
            shown=shown == "1",
            current_order=_menu_order(await get_all_settings(session)),
            catalog=DEFAULT_MENU_ORDER,
            show_flags=sync_show_flags_for_order,
        )
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    await callback.answer(feedback.SAVED)
    await _render_menu_order(callback, session, "adm:st:sec:menu")


@settings_actor_required
@router.callback_query(
    F.data.startswith("adm:st:menu:up:") | F.data.startswith("adm:st:menu:dn:")
)
async def menu_reorder(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    parts = callback.data.split(":")
    direction, idx = parts[3], int(parts[4])
    from app.bot.keyboards import DEFAULT_MENU_ORDER, REMOVED_MENU_KEYS, sync_show_flags_for_order

    order = [
        p.strip()
        for p in (await get_setting(session, "menu_order") or "").split(",")
        if p.strip() and p.strip() in DEFAULT_MENU_ORDER and p.strip() not in REMOVED_MENU_KEYS
    ]
    if "shop" not in order:
        order.insert(0, "shop")
    if idx < 0 or idx >= len(order):
        await callback.answer()
        return
    swap = idx - 1 if direction == "up" else idx + 1
    if swap < 0 or swap >= len(order):
        await callback.answer("انتهای لیست")
        return
    order[idx], order[swap] = order[swap], order[idx]
    await set_setting(session, "menu_order", ",".join(order))

    for key, val in sync_show_flags_for_order(order).items():
        await set_setting(session, key, val)
    await callback.answer()
    await _render_menu_order(callback, session, "adm:st:sec:menu")


# ----- Supports -----


@settings_actor_required
@router.callback_query(F.data == "adm:st:sup:add")
async def support_add_start(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
):
    _ = session
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    await callback.answer()
    await state.update_data(support_edit_id=None, edit_loc=("support", ""))
    from app.bot.nav_input import ask_text

    await ask_text(
        callback,
        state,
        prompt="عنوان پشتیبان (مثلاً پشتیبان ربات):\n" + PREMIUM_ICON_HINT,
        cancel_code="adm_set",
        fsm_state=SettingsStates.support_title,
        edit=True,
    )


@settings_actor_required
@router.message(SettingsStates.support_title)
async def support_title_msg(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
):
    _ = session
    if not _is_admin(db_user):
        await state.clear()
        await message.answer(feedback.NOT_ADMIN)
        return
    text = (message.text or "").strip()
    if kb.is_cancel_text(text):
        from app.bot.nav_input import try_legacy_cancel

        if await try_legacy_cancel(message, state, session, db_user):
            return
        await _silent_settings_cancel(message, state, session, db_user)
        return
    title, icon = split_label_and_icon(message.text, message.entities)
    await state.update_data(support_title=title, support_icon=icon)
    from app.bot.nav_input import ask_text

    await ask_text(
        message,
        state,
        prompt="یوزرنیم یا آیدی تلگرام را بفرستید:\n<code>@user</code> یا عدد",
        cancel_code="adm_set",
        fsm_state=SettingsStates.support_telegram,
        edit=False,
    )


@settings_actor_required
@router.message(SettingsStates.support_telegram)
async def support_telegram_msg(
    message: Message, state: FSMContext, session: AsyncSession, db_user: BotUser
):
    if not _is_admin(db_user):
        await state.clear()
        await message.answer(feedback.NOT_ADMIN)
        return
    text = (message.text or "").strip()
    if kb.is_cancel_text(text):
        from app.bot.nav_input import try_legacy_cancel

        if await try_legacy_cancel(message, state, session, db_user):
            return
        await _silent_settings_cancel(message, state, session, db_user)
        return
    data = await state.get_data()
    await state.clear()
    item, err = await upsert_support_contact(
        session,
        contact_id=data.get("support_edit_id"),
        title=data.get("support_title") or "پشتیبان",
        telegram=text,
        enabled=True,
        icon_custom_emoji_id=data.get("support_icon"),
    )
    if err:
        await message.answer(f"❌ {err}")
        return
    await message.answer(
        f"ذخیره شد ✅\n{item['title']} — <code>{item['telegram']}</code>",
        reply_markup=_kb([[InlineKeyboardButton(text="🎧 پشتیبان‌ها", callback_data="adm:st:sec:support")]]),
    )


@settings_actor_required
@router.callback_query(F.data.startswith("adm:st:sup:v:"))
async def support_view(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    cid = callback.data.split(":")[-1]
    panel = await _support_view_panel(session, cid)
    if panel is None:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(panel[0], reply_markup=panel[1])


async def _support_view_panel(session: AsyncSession, cid: str) -> Panel | None:
    c = next((x for x in await get_support_contacts(session) if x["id"] == cid), None)
    if not c:
        return None
    url = support_chat_url(c["telegram"]) or "—"
    text = (
        f"🎧 <b>{c['title']}</b>\n"
        f"<code>{c['telegram']}</code>\n"
        f"{url}\n"
        f"{'فعال' if c.get('enabled', True) else 'خاموش'}"
    )
    rows = [
        [
            InlineKeyboardButton(
                text="خاموش" if c.get("enabled", True) else "روشن",
                callback_data=f"adm:st:sup:tog:{cid}",
            ),
            InlineKeyboardButton(text="🎨 رنگ", callback_data=f"adm:st:sup:color:{cid}"),
            InlineKeyboardButton(text="ویرایش", callback_data=f"adm:st:sup:edit:{cid}"),
            InlineKeyboardButton(text="حذف", callback_data=f"adm:st:sup:del:{cid}"),
        ],
        _back_row("adm:st:sec:support"),
    ]
    return text, _kb(rows)


@settings_actor_required
@router.callback_query(F.data.startswith("adm:st:sup:tog:"))
async def support_toggle(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    cid = callback.data.split(":")[-1]
    c = next((x for x in await get_support_contacts(session) if x["id"] == cid), None)
    if not c:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await upsert_support_contact(
        session,
        contact_id=cid,
        title=c["title"],
        telegram=c["telegram"],
        sort=int(c.get("sort") or 0),
        enabled=not c.get("enabled", True),
    )
    await callback.answer(feedback.SAVED)
    c2 = next((x for x in await get_support_contacts(session) if x["id"] == cid), None)
    if not c2 or not callback.message:
        return
    url = support_chat_url(c2["telegram"]) or "—"
    text = (
        f"🎧 <b>{c2['title']}</b>\n<code>{c2['telegram']}</code>\n{url}\n"
        f"{'فعال' if c2.get('enabled', True) else 'خاموش'}"
    )
    rows = [
        [
            InlineKeyboardButton(
                text="خاموش" if c2.get("enabled", True) else "روشن",
                callback_data=f"adm:st:sup:tog:{cid}",
            ),
            InlineKeyboardButton(text="🎨 رنگ", callback_data=f"adm:st:sup:color:{cid}"),
            InlineKeyboardButton(text="ویرایش", callback_data=f"adm:st:sup:edit:{cid}"),
            InlineKeyboardButton(text="حذف", callback_data=f"adm:st:sup:del:{cid}"),
        ],
        _back_row("adm:st:sec:support"),
    ]
    await callback.message.edit_text(text, reply_markup=_kb(rows))


@settings_actor_required
@router.callback_query(F.data.regexp(r"^adm:st:sup:color:[^:]+$"))
async def support_color_picker(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    cid = callback.data.split(":")[-1]
    c = next((x for x in await get_support_contacts(session) if x["id"] == cid), None)
    if not c:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    ui = await get_all_settings(session)
    markup = kb.item_button_style_picker_keyboard(
        callback_prefix=f"adm:st:sup:color:set:{cid}",
        back_callback=f"adm:st:sup:v:{cid}",
        inherit_label="ارث از پشتیبانی",
        ui=ui,
    )
    if callback.message:
        await callback.message.edit_text(
            f"🎨 رنگ دکمه «{c['title']}» را انتخاب کنید:",
            reply_markup=markup,
        )


@settings_actor_required
@router.callback_query(F.data.startswith("adm:st:sup:color:set:"))
async def support_color_set(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    from app.services.button_styles import parse_item_button_style_callback

    parts = callback.data.split(":")
    if len(parts) < 7:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    cid = parts[5]
    style = parse_item_button_style_callback(parts[6])
    c = next((x for x in await get_support_contacts(session) if x["id"] == cid), None)
    if not c:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await upsert_support_contact(
        session,
        contact_id=cid,
        title=c["title"],
        telegram=c["telegram"],
        sort=int(c.get("sort") or 0),
        enabled=bool(c.get("enabled", True)),
        button_style=style,
    )
    await callback.answer(feedback.SAVED)
    c2 = next((x for x in await get_support_contacts(session) if x["id"] == cid), None)
    if not c2 or not callback.message:
        return
    url = support_chat_url(c2["telegram"]) or "—"
    text = (
        f"🎧 <b>{c2['title']}</b>\n"
        f"<code>{c2['telegram']}</code>\n"
        f"{url}\n"
        f"{'فعال' if c2.get('enabled', True) else 'خاموش'}"
    )
    rows = [
        [
            InlineKeyboardButton(
                text="خاموش" if c2.get("enabled", True) else "روشن",
                callback_data=f"adm:st:sup:tog:{cid}",
            ),
            InlineKeyboardButton(text="🎨 رنگ", callback_data=f"adm:st:sup:color:{cid}"),
            InlineKeyboardButton(text="ویرایش", callback_data=f"adm:st:sup:edit:{cid}"),
            InlineKeyboardButton(text="حذف", callback_data=f"adm:st:sup:del:{cid}"),
        ],
        _back_row("adm:st:sec:support"),
    ]
    await callback.message.edit_text(text, reply_markup=_kb(rows))


@settings_actor_required
@router.callback_query(F.data.startswith("adm:st:sup:edit:"))
async def support_edit_start(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    cid = callback.data.split(":")[-1]
    c = next((x for x in await get_support_contacts(session) if x["id"] == cid), None)
    if not c:
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    await state.update_data(support_edit_id=cid, edit_loc=("support", cid))
    from app.bot.nav_input import ask_text

    await ask_text(
        callback,
        state,
        prompt=f"عنوان جدید (فعلی: {c['title']}):\n" + PREMIUM_ICON_HINT,
        cancel_code="adm_set",
        fsm_state=SettingsStates.support_title,
        edit=True,
    )


@settings_actor_required
@router.callback_query(F.data.startswith("adm:st:sup:del:"))
async def support_delete(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    await delete_support_contact(session, callback.data.split(":")[-1])
    await callback.answer(feedback.DELETED)
    await _render_supports(callback, session)


# ----- Trial -----


async def _ensure_trial(session: AsyncSession) -> Plan:
    trial = (
        await session.execute(
            select(Plan).where(Plan.is_trial.is_(True), Plan.owner_reseller_id.is_(None))
        )
    ).scalar_one_or_none()
    if trial:
        return trial
    trial = Plan(
        name="تست رایگان",
        price=0,
        duration_days=1,
        data_limit_gb=1,
        is_trial=True,
        is_active=True,
        description="پلن تست رایگان",
    )
    session.add(trial)
    await session.commit()
    await session.refresh(trial)
    return trial


@settings_actor_required
@router.callback_query(F.data == "adm:st:trial:name")
async def trial_ask_name(callback: CallbackQuery, state: FSMContext, db_user: BotUser):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    await callback.answer()
    await state.update_data(edit_loc=(TRIAL_SECTION, "trial"))
    from app.bot.nav_input import ask_text

    await ask_text(
        callback,
        state,
        prompt="نام پلن تست:",
        cancel_code="adm_set",
        fsm_state=SettingsStates.trial_name,
        edit=True,
    )


@settings_actor_required
@router.message(SettingsStates.trial_name)
async def trial_save_name(
    message: Message, state: FSMContext, session: AsyncSession, db_user: BotUser
):
    if not _is_admin(db_user):
        await state.clear()
        await message.answer(feedback.NOT_ADMIN)
        return
    text = (message.text or "").strip()
    if kb.is_cancel_text(text):
        from app.bot.nav_input import try_legacy_cancel

        if await try_legacy_cancel(message, state, session, db_user):
            return
        await _silent_settings_cancel(message, state, session, db_user)
        return
    trial = await _ensure_trial(session)
    trial.name = text[:128]
    await session.commit()
    await _finish_settings_text_edit(message, state, session, db_user, loc=(TRIAL_SECTION, "trial"),
    )


@settings_actor_required
@router.callback_query(F.data == "adm:st:trial:days")
async def trial_ask_days(callback: CallbackQuery, state: FSMContext, db_user: BotUser):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    await callback.answer()
    await state.update_data(edit_loc=(TRIAL_SECTION, "trial"))
    from app.bot.nav_input import ask_text

    await ask_text(
        callback,
        state,
        prompt="مدت به روز:",
        cancel_code="adm_set",
        fsm_state=SettingsStates.trial_days,
        edit=True,
    )


@settings_actor_required
@router.message(SettingsStates.trial_days)
async def trial_save_days(
    message: Message, state: FSMContext, session: AsyncSession, db_user: BotUser
):
    if not _is_admin(db_user):
        await state.clear()
        await message.answer(feedback.NOT_ADMIN)
        return
    text = (message.text or "").strip()
    if kb.is_cancel_text(text):
        from app.bot.nav_input import try_legacy_cancel

        if await try_legacy_cancel(message, state, session, db_user):
            return
        await _silent_settings_cancel(message, state, session, db_user)
        return
    try:
        days = max(1, int(text))
    except ValueError:
        await message.answer("عدد معتبر")
        return
    trial = await _ensure_trial(session)
    trial.duration_days = days
    await session.commit()
    await _finish_settings_text_edit(message, state, session, db_user, loc=(TRIAL_SECTION, "trial"),
    )


@settings_actor_required
@router.callback_query(F.data == "adm:st:trial:gb")
async def trial_ask_gb(callback: CallbackQuery, state: FSMContext, db_user: BotUser):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    await callback.answer()
    await state.update_data(edit_loc=(TRIAL_SECTION, "trial"))
    from app.bot.nav_input import ask_text

    await ask_text(
        callback,
        state,
        prompt="حجم را به گیگابایت بفرستید، یا «♾ نامحدود» را بزنید:",
        cancel_code="adm_set",
        fsm_state=SettingsStates.trial_gb,
        edit=True,
        quick=(UNLIMITED_ANSWER,),
    )


@settings_actor_required
@router.message(SettingsStates.trial_gb)
async def trial_save_gb(
    message: Message, state: FSMContext, session: AsyncSession, db_user: BotUser
):
    if not _is_admin(db_user):
        await state.clear()
        await message.answer(feedback.NOT_ADMIN)
        return
    text = (message.text or "").strip()
    if kb.is_cancel_text(text):
        from app.bot.nav_input import try_legacy_cancel

        if await try_legacy_cancel(message, state, session, db_user):
            return
        await _silent_settings_cancel(message, state, session, db_user)
        return
    try:
        gb = float(text)
    except ValueError:
        await message.answer("عدد معتبر")
        return
    trial = await _ensure_trial(session)
    trial.data_limit_gb = None if gb <= 0 else gb
    await session.commit()
    await _finish_settings_text_edit(message, state, session, db_user, loc=(TRIAL_SECTION, "trial"),
    )


@settings_actor_required
@router.callback_query(F.data == "adm:st:trial:tpl")
async def trial_pick_tpl(
    callback: CallbackQuery,
    db_user: BotUser,
    state: FSMContext | None = None,
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    await callback.answer()
    try:
        templates = await get_pg().get_user_templates_simple()
    except Exception:
        templates = []
    rows: list[list[InlineKeyboardButton]] = []
    for t in templates[:15]:
        tid = t.get("id")
        if tid is None:
            continue
        name = t.get("name") or f"قالب {tid}"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"#{tid} {name}"[:40],
                    callback_data=f"adm:st:trial:settpl:{tid}",
                )
            ]
        )
    if not rows:
        rows.append([InlineKeyboardButton(text=feedback.NO_TEMPLATES, callback_data="adm:st:sub:service:trial")])
    rows.append(_back_row("adm:st:sub:service:trial"))
    if callback.message:
        await callback.message.edit_text(feedback.PICK_TEMPLATE, reply_markup=_kb(rows))


@settings_actor_required
@router.callback_query(F.data.startswith("adm:st:trial:settpl:"))
async def trial_set_tpl(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    tid = int(callback.data.split(":")[-1])
    trial = await _ensure_trial(session)
    trial.pg_template_id = tid
    trial.pg_group_ids = None
    await session.commit()
    await callback.answer(feedback.SAVED)
    await _render_trial(callback, session)


@settings_actor_required
@router.callback_query(F.data == "adm:st:trial:grp")
async def trial_pick_grp(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: BotUser
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    trial = await _ensure_trial(session)
    selected: list[int] = []
    if trial.pg_group_ids:
        for part in str(trial.pg_group_ids).split(","):
            if part.strip().isdigit():
                selected.append(int(part.strip()))
    await state.update_data(trial_groups=selected)
    await callback.answer()
    await _show_trial_groups(callback, state)


async def _show_trial_groups(callback: CallbackQuery, state: FSMContext) -> None:
    selected = [int(x) for x in ((await state.get_data()).get("trial_groups") or [])]
    try:
        groups = await get_pg().get_groups_simple()
    except Exception:
        groups = []
    rows: list[list[InlineKeyboardButton]] = []
    for g in groups[:20]:
        gid = g.get("id")
        if gid is None:
            continue
        gid = int(gid)
        mark = "✅ " if gid in selected else ""
        name = g.get("name") or f"گروه {gid}"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{mark}{name}"[:40],
                    callback_data=f"adm:st:trial:toggrp:{gid}",
                )
            ]
        )
    if rows:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"تأیید ({len(selected)})",
                    callback_data="adm:st:trial:grpdone",
                )
            ]
        )
    else:
        rows.append([InlineKeyboardButton(text=feedback.NO_GROUPS, callback_data="adm:st:sub:service:trial")])
    rows.append(_back_row("adm:st:sub:service:trial"))
    if callback.message:
        await callback.message.edit_text(feedback.PICK_GROUPS, reply_markup=_kb(rows))


@settings_actor_required
@router.callback_query(F.data.startswith("adm:st:trial:toggrp:"))
async def trial_tog_grp(callback: CallbackQuery, state: FSMContext, db_user: BotUser):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    gid = int(callback.data.split(":")[-1])
    selected = [int(x) for x in ((await state.get_data()).get("trial_groups") or [])]
    if gid in selected:
        selected = [x for x in selected if x != gid]
    else:
        selected.append(gid)
    await state.update_data(trial_groups=selected)
    await callback.answer()
    await _show_trial_groups(callback, state)


@settings_actor_required
@router.callback_query(F.data == "adm:st:trial:grpdone")
async def trial_grp_done(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, db_user: BotUser
):
    if not _is_admin(db_user):
        await callback.answer(feedback.NOT_ADMIN, show_alert=True)
        return
    selected = [int(x) for x in ((await state.get_data()).get("trial_groups") or [])]
    if not selected:
        await callback.answer("دست‌کم یک گروه انتخاب کنید", show_alert=True)
        return
    trial = await _ensure_trial(session)
    trial.pg_group_ids = ",".join(str(x) for x in selected)
    trial.pg_template_id = None
    await session.commit()
    await state.update_data(trial_groups=[])
    await callback.answer(feedback.SAVED)
    await _render_trial(callback, session)
