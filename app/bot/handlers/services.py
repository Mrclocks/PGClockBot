from __future__ import annotations

import asyncio
import html
from functools import partial

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.filters import Command
from aiogram.types import Message
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.auto_renew_settings import offered_actions
from app.services.button_styles import normalize_style, resolve_category_button_style
from app.services.user_errors import domain_error_text
from app.services.service_period import period_view
from app.services.catalog_pricing import displayed_quote, price_html, quote_product, sale_price
from app.bot import cancellation_screen, keyboards as kb
from app.bot.chat_cleanup import forget_single_message, keep_message
from app.bot.chat_screen import skip_sweep
from app.bot.list_pages import page_line, page_number
from app.bot.nav_inline import ServiceCardOptions, service_card_keyboard, service_more_keyboard
from app.bot.renewal_keyboards import (
    OTHER_CATEGORY_CODE,
    OTHER_CATEGORY_LABEL,
    renewal_category_keyboard,
    renewal_keyboard,
)
from app.bot.tg_utils import answer_rich_or_text, safe_edit_text
from app.config import get_settings
from app.db.models import BotUser, UserService
from app.services.formatting import format_message, format_toman, service_card
from app.services.orders import get_catalog_plan
from app.services.renewal_category import OTHER_CATEGORY_NOTICE, renewal_unavailable_text
from app.services.pasarguard import absolutize_subscription_url, get_pg
from app.services.service_cancellation_settings import cancellation_policy
from app.services.bot_text_render import text_html
from app.services.rich_screens import SERVICE_CARD, shows_rich
from app.services.service_card_rich import build_service_card_rich
from app.services.service_connection_info import connection_lines_html, connection_rows, with_first_connection
from app.services.delivery import RichDeliveryOutcome, send_subscription_qr_photo
from app.services.renewal_preview_rich import build_renewal_preview_rich
from app.services.subscription_link_card import send_link_card
from app.services.service_cancellations import cancellation_offer, request_cancellation, shows_cancel_button
from app.services.service_emergency import desk_policy, shows_button as emergency_shows_button
from app.services.service_freeze import freeze_button
from app.services.service_hold_guard import hold_marks, held_card_text
from app.services.service_transfer import transfer_button
from app.services.service_link_reset import link_reset_button
from app.services.service_reservations import shows_reservation_button
from app.services.service_import import is_external_service
from app.services.service_panel_presence import (
    ABSENT,
    CUSTOMER_TEXT,
    PRESENT,
    STATUS_LABEL,
    record_presence,
    refresh_service_presence,
)
from app.services.support_button import SUPPORT_HOME_CALLBACK, support_button
from app.services.service_list_status import is_service_ended, load_service_list
from app.services.service_preferences import service_label
from app.services.service_plan_change import may_change_plan
from app.services.service_scope import customer_may_use_service
from app.services.users import current_shop_reseller_id, get_all_settings
from app.services.redact import user_safe_error
from app.services.service_link_repair import ensure_saved_link, refresh_saved_link
from app.services.service_live_info import LINK_REFUSED_CODE, fetch_live_service_info, with_stored_quota
from app.services.catalog_descriptions import with_descriptions
from app.services.plan_categories import shop_category_map
from app.services.renewal_suggestion import renewal_suggestion
from app.services.service_renewals import RenewalChoices, load_renewal_choices
from app.services.telegram_proxy import service_telegram_proxies
from app.services.wireguard_delivery import REASON_DISABLED, REASON_UNAVAILABLE, fetch_wireguard, service_has_wireguard
from app.services.wireguard_send import send_wireguard_files
from app.services import bot_feedback_texts as feedback
from app.services.screen_titles import screen_caption, screen_heading, with_caption
import logging

logger = logging.getLogger(__name__)

router = Router(name="services")

QR_DELETE_CALLBACK = "svc:qrdel"
QR_BACK_PREFIX = "svc:qrback:"
QR_DELETE_TOO_OLD = "این پیام قدیمی است و تلگرام اجازهٔ پاک کردنش را نمی‌دهد؛ می‌توانید خودتان آن را پاک کنید."
NO_PACKS = "فروشگاه الان بستهٔ حجم یا زمان برای این سرویس نگذاشته است."
NO_PACKS_OF_KIND = "فروشگاه الان بستهٔ {kind} برای این سرویس نگذاشته است."
WIREGUARD_NONE = "این سرویس فایل WireGuard ندارد."
WIREGUARD_SEND_FAILED = "ارسال فایل انجام نشد. دوباره امتحان کنید."
WIREGUARD_NOT_READY = {
    REASON_DISABLED: "دریافت فایل WireGuard فعلاً در پنل خاموش است. به پشتیبانی خبر دهید.",
    REASON_UNAVAILABLE: "پنل الان پاسخ نداد. چند دقیقهٔ دیگر دوباره امتحان کنید.",
}

class CancellationStates(StatesGroup):
    reason = State()


def card_callback(service_id: int) -> str:
    """Screens opened from the service card itself back up to that card."""
    return f"svc:view:{int(service_id)}"


def more_callback(service_id: int) -> str:
    """Screens opened from «⚙️ بیشتر» back up to it."""
    return f"svc:more:{int(service_id)}"


async def _more_options(
    session: AsyncSession, svc: UserService, ui: dict, *, wireguard: bool, telegram_proxy: bool
) -> ServiceCardOptions:
    """Which optional actions this service's «⚙️ بیشتر» shows, each as its own service decides."""
    policy = await desk_policy(session, ui, current_shop_reseller_id())
    return ServiceCardOptions(
        wireguard=wireguard,
        telegram_proxy=telegram_proxy,
        emergency=await emergency_shows_button(session, svc, policy),
        link_reset=await link_reset_button(session, svc, ui),
        freeze=await freeze_button(session, svc, ui),
        transfer=await transfer_button(session, svc, ui),
        cancel=shows_cancel_button(svc, ui) and not is_external_service(svc),
        reserve=shows_reservation_button(svc, ui),
    )


def service_back_markup(service_id: int, ui: dict | None = None) -> InlineKeyboardMarkup:
    """A result screen about one service backs up to that service's card."""
    return InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(ui, f"svc:view:{int(service_id)}")]])


async def _cancellation_offer_view(
    session: AsyncSession, db_user: BotUser, service_id: int
) -> tuple[str, InlineKeyboardMarkup]:
    """The «لغو سرویس» screen of ``service_id``; raises ValueError for a service the customer cannot use."""
    ui = await get_all_settings(session)
    offer = await cancellation_offer(session, db_user, service_id, shop_id=current_shop_reseller_id(), ui=ui)
    return cancellation_screen.offer_screen(offer, service_id, get_settings().currency, ui=ui)


@router.callback_query(F.data.regexp(r"^svc:cancel:\d{1,10}$"))
async def svc_cancel(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    try:
        text, markup = await _cancellation_offer_view(session, db_user, int(callback.data.split(":")[-1]))
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    if callback.message:
        await safe_edit_text(callback.message, text, reply_markup=markup)
    await callback.answer()


@router.callback_query(F.data.regexp(r"^svc:cancelnew:\d{1,10}$"))
async def svc_cancel_new(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext):
    from app.bot.nav_input import ask_text

    service_id = int(callback.data.split(":")[-1])
    try:
        offer = await cancellation_offer(
            session, db_user, service_id, shop_id=current_shop_reseller_id(), ui=await get_all_settings(session)
        )
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    if not offer.can_request:
        await callback.answer(offer.blocked_reason or feedback.INVALID, show_alert=True)
        return
    await state.update_data(cancellation_service_id=service_id, cancellation_reason=None)
    await callback.answer()
    await ask_text(
        callback,
        state,
        prompt=cancellation_screen.REASON_PROMPT,
        cancel_code="svc_cnl",
        fsm_state=CancellationStates.reason,
        edit=True,
    )


async def _submit_cancellation(
    session: AsyncSession, db_user: BotUser, service_id: int, reason: str
) -> str:
    """Record the request under the shop's settings; the text tells the customer what happened."""
    row = await request_cancellation(
        session, db_user, service_id, shop_id=current_shop_reseller_id(), reason=reason,
        ui=await get_all_settings(session),
    )
    return cancellation_screen.result_text(row, get_settings().currency)


@router.message(CancellationStates.reason, F.text)
async def svc_cancel_reason(message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext):
    from app.bot.nav_input import finish_text_step, try_legacy_cancel

    if kb.is_cancel_text(message.text):
        if await try_legacy_cancel(message, state, session, db_user):
            return
        await state.set_state(None)
        await message.answer(feedback.CANCELLED)
        return
    data = await state.get_data()
    service_id = int(data.get("cancellation_service_id") or 0)
    reason = (message.text or "").strip()
    ui = await get_all_settings(session)
    try:
        if cancellation_policy(ui).is_auto:
            if not reason or len(reason) > 1000:
                raise ValueError("دلیل لغو را بین ۱ تا ۱۰۰۰ نویسه بنویسید")
            offer = await cancellation_offer(session, db_user, service_id, shop_id=current_shop_reseller_id(), ui=ui)
            if not offer.can_request:
                raise ValueError(offer.blocked_reason or "درخواست لغو ممکن نیست")
            # Automatic cancellation cannot be undone, so the customer confirms the amount first.
            await state.update_data(cancellation_reason=reason)
            await state.set_state(None)
            text, markup = cancellation_screen.confirm_screen(offer, service_id, get_settings().currency, ui=ui)
            await finish_text_step(message, state, text=text, inline=markup)
            return
        text = await _submit_cancellation(session, db_user, service_id, reason)
    except ValueError as exc:
        await message.answer(domain_error_text(exc))
        return
    await state.set_state(None)
    await finish_text_step(message, state, text=text, inline=service_back_markup(service_id, ui))


@router.callback_query(F.data.regexp(r"^svc:cancelok:\d{1,10}$"))
async def svc_cancel_confirm(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext):
    service_id = int(callback.data.split(":")[-1])
    data = await state.get_data()
    reason = str(data.get("cancellation_reason") or "")
    if int(data.get("cancellation_service_id") or 0) != service_id or not reason:
        await callback.answer("دلیل لغو پیدا نشد؛ دوباره از «لغو سرویس» شروع کنید.", show_alert=True)
        return
    try:
        text = await _submit_cancellation(session, db_user, service_id, reason)
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    await state.update_data(cancellation_reason=None)
    await callback.answer()
    if callback.message:
        ui = await get_all_settings(session)
        await safe_edit_text(callback.message, text, reply_markup=service_back_markup(service_id, ui))


@router.callback_query(F.data == "campaign:optout")
async def campaign_optout(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    from app.services.campaigns import set_marketing_preference
    from app.services.users import current_shop_reseller_id
    await set_marketing_preference(session, db_user.id, shop_id=current_shop_reseller_id(), enabled=False)
    await callback.answer("پیام‌های پیشنهادی این فروشگاه قطع شد. برای فعال‌سازی: /marketing", show_alert=True)

@router.message(Command("marketing"))
async def marketing_settings(message: Message, session: AsyncSession, db_user: BotUser):
    await message.answer("دریافت پیام‌های پیشنهادی همین فروشگاه:", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="فعال", callback_data="campaign:optin"),
        InlineKeyboardButton(text="غیرفعال", callback_data="campaign:optout"),
    ]]))

@router.callback_query(F.data == "campaign:optin")
async def campaign_optin(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    from app.services.campaigns import set_marketing_preference
    from app.services.users import current_shop_reseller_id
    await set_marketing_preference(session, db_user.id, shop_id=current_shop_reseller_id(), enabled=True)
    await callback.answer("دریافت پیام‌های پیشنهادی فعال شد.", show_alert=True)

AUTOMATION_TITLE = "🔂 تمدید خودکار سرویس"
AUTOMATION_PRIORITY_NOTE = "اگر افزایش خودکار زمان یا حجم هم روشن باشد، برای همان مورد بستهٔ انتخاب‌شده اولویت دارد."


async def _show_automation(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, service_id: int) -> None:
    from app.services.auto_renew_timing import renew_timing, run_time_text
    from app.services.service_automation import (
        ACTIONS, CHOICE_FIELDS, LABELS, SHOP_OFF, automation_choices,
        get_automation, leaves_category, owned_automation_service, selected_choice,
    )
    service = await owned_automation_service(session, db_user, service_id)
    ui = await get_all_settings(session)
    offered = offered_actions(ui)
    if not offered:
        raise ValueError(SHOP_OFF)
    timing = renew_timing(ui)
    row = await get_automation(session, service)
    choices = await automation_choices(session, service)
    await session.commit()
    lines = [
        f"سرویس: <code>{html.escape(service.pg_username)}</code>",
        "هزینه با قیمت فعلی پلن یا بسته، فقط از کیف پول همین فروشگاه پرداخت می‌شود.",
    ]
    buttons = []
    if row.needs_review:
        lines.append(f"⚠️ سفارش #{row.pending_order_id} نیاز به بررسی پشتیبانی دارد؛ اجرای خودکار متوقف است.")
    shown: list[str] = []
    for action in ACTIONS:
        enabled = getattr(row, f"{action}_enabled")
        choice_id = getattr(row, CHOICE_FIELDS[action])
        if action not in offered:
            continue
        # Keep stale settings reachable even after the last pack is removed.
        if action != "renew" and not (choices[action] or enabled or choice_id or getattr(row, f"{action}_notice")):
            continue
        shown.append(action)
        choice = await selected_choice(session, row, action)
        label = f"{html.escape(choice.name)} — {format_toman(sale_price(choice))}" if choice else "انتخاب نشده / در دسترس نیست"
        lines.append(f"\n{'✅' if enabled else '▫️'} <b>{LABELS[action]}</b>\n{label}")
        if choice:
            lines.append(f"⏱ زمان اجرا: {run_time_text(action, choice, timing)}")
        if leaves_category(action, choice):
            lines.append(OTHER_CATEGORY_NOTICE)
        if enabled and not choice:
            lines.append("⚠️ پلن یا بسته قبلی حذف یا غیرفعال شده؛ گزینه جدید انتخاب کنید.")
        buttons.append([
            InlineKeyboardButton(text=f"{'☑️' if enabled else '⬜️'} {LABELS[action]}", callback_data=f"svc:autotoggle:{service_id}:{action}"),
            InlineKeyboardButton(text="انتخاب پلن" if action == "renew" else "انتخاب بسته", callback_data=f"svc:autopick:{service_id}:{action}"),
        ])
    if len(shown) > 1:
        lines.append(AUTOMATION_PRIORITY_NOTE)
    lines.append("\nبا روشن کردن هر گزینه، خرید تکرارشونده از کیف پول را فعال می‌کنید. موجودی ناکافی باعث خرید نمی‌شود؛ پس از شارژ دوباره تلاش می‌شود.")
    buttons.append([kb.back_button(ui, card_callback(service_id))])
    if callback.message:
        await safe_edit_text(callback.message, format_message(AUTOMATION_TITLE, "\n".join(lines)), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))

@router.callback_query(F.data.startswith("svc:auto:"))
async def svc_auto(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    try:
        service_id = int(callback.data.split(":")[-1])
        await _show_automation(callback, session, db_user, service_id)
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    await callback.answer()

@router.callback_query(F.data.startswith("svc:autopick:"))
async def svc_auto_pick(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    from app.services.service_automation import ACTIONS, LABELS, SHOP_OFF, automation_choices, owned_automation_service
    from app.services.plan_categories import (
        plans_in_category,
        shop_categories_for_menu,
        shop_category_map,
        uncategorized_fixed_plans,
    )
    from app.services.service_addons import amount_label

    try:
        parts = callback.data.split(":")
        service_id = int(parts[2])
        action = parts[3]
        category_raw = parts[4] if len(parts) > 4 else None
        if action not in ACTIONS:
            raise ValueError("تنظیم نامعتبر است")
        service = await owned_automation_service(session, db_user, service_id)
        if action not in offered_actions(await get_all_settings(session)):
            raise ValueError(SHOP_OFF)
        choices = (await automation_choices(session, service))[action]
        if not choices:
            raise ValueError("پلن یا بسته فعالی موجود نیست")
        category_id = None
        if category_raw not in (None, "none"):
            category_id = int(category_raw)
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    except IndexError:
        await callback.answer(feedback.INVALID, show_alert=True)
        return

    categories = await shop_category_map(session)
    ui = await get_all_settings(session)
    back_callback = f"svc:auto:{service_id}"
    title = f"⚙️ {LABELS[action]}"
    body = "با انتخاب گزینه، این قابلیت روشن می‌شود و هر بار که موعدش برسد، هزینه از کیف پول پرداخت می‌شود."
    if action == "renew":
        menu_categories = await shop_categories_for_menu(session, fixed_plans=choices)
        if menu_categories and category_raw is None:
            # Categories come first; plans are listed only after one is chosen.
            buttons = [[InlineKeyboardButton(
                text=kb._category_button_label(cat),
                callback_data=f"svc:autopick:{service_id}:{action}:{cat.id}",
                style=resolve_category_button_style(ui, cat),
                icon_custom_emoji_id=getattr(cat, "icon_custom_emoji_id", None) or None,
            )] for cat in menu_categories]
            if uncategorized_fixed_plans(choices):
                buttons.append([InlineKeyboardButton(
                    text="سایر", callback_data=f"svc:autopick:{service_id}:{action}:none"
                )])
            buttons.append([kb.back_button(ui, back_callback)])
            await callback.answer()
            if callback.message:
                await safe_edit_text(callback.message, format_message(title, "ابتدا دسته‌بندی پلن را انتخاب کنید."), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
            return
        if menu_categories:
            choices = plans_in_category(choices, category_id)
            back_callback = f"svc:autopick:{service_id}:{action}"
            if not choices:
                await callback.answer(feedback.NO_PLANS_IN_CATEGORY, show_alert=True)
                return
    buttons = [[InlineKeyboardButton(
        text=f"{p.name}{' — +' + amount_label(p) if action != 'renew' else ''} — {format_toman(sale_price(p))}",
        callback_data=f"svc:autoset:{service_id}:{action}:{p.id}",
        style=kb.plan_color(ui, p, categories) if action == "renew" else normalize_style(p.button_style) or None,
        icon_custom_emoji_id=kb.category_icon_for(p, categories),
    )] for p in choices]
    buttons.append([kb.back_button(ui, back_callback)])
    await callback.answer()
    if callback.message:
        await safe_edit_text(callback.message, format_message(title, body), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))

@router.callback_query(F.data.startswith("svc:autotoggle:"))
async def svc_auto_toggle(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    from app.services.service_automation import (
        ACTIONS, configure_automation, get_automation,
        owned_automation_service, selected_choice,
    )
    try:
        _, _, service_id, action = callback.data.split(":")
        service_id = int(service_id)
        if action not in ACTIONS:
            raise ValueError("تنظیم نامعتبر است")
        service = await owned_automation_service(session, db_user, service_id)
        row = await get_automation(session, service)
        enabled = not getattr(row, f"{action}_enabled")
        if enabled and await selected_choice(session, row, action) is None:
            await session.commit()
            # Open selection without enabling an incomplete configuration.
            from app.bot.handlers.reply_nav import _SoftCallback
            await svc_auto_pick(_SoftCallback(callback.message, f"svc:autopick:{service_id}:{action}"), session, db_user)
            await callback.answer()
            return
        await configure_automation(session, db_user, service_id, action, enabled=enabled)
        await _show_automation(callback, session, db_user, service_id)
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    await callback.answer(feedback.SAVED)

@router.callback_query(F.data.startswith("svc:autoset:"))
async def svc_auto_set(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    from app.services.service_automation import configure_automation
    try:
        _, _, service_id, action, choice_id = callback.data.split(":")
        service_id = int(service_id)
        await configure_automation(session, db_user, service_id, action, enabled=True, choice_id=int(choice_id))
        await _show_automation(callback, session, db_user, service_id)
    except ValueError as exc:
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    await callback.answer("انتخاب شد و قابلیت روشن شد")

async def _reseller_capacity_list_label(
    session: AsyncSession,
    db_user: BotUser,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> str | None:
    from app.services.reseller_access import load_reseller_my_service_profile
    from app.services.resellers import reseller_my_service_list_label

    profile = await load_reseller_my_service_profile(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if profile is None:
        return None
    return reseller_my_service_list_label(profile)


@router.callback_query((F.data == "svc:list") | F.data.startswith("svc:list:p:"))
async def svc_list(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    await callback.answer()
    ui = await get_all_settings(session)
    service_list = await load_service_list(session, db_user.id, current_shop_reseller_id())
    services = service_list.services
    reseller_label = await _reseller_capacity_list_label(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    from app.bot.service_import_ui import EMPTY_LIST_HINT, empty_services_keyboard, import_in_services

    allow_import = import_in_services(ui)
    if not services and not reseller_label:
        if callback.message:
            from app.services.rich_text import outbound_setting_text

            text, send_kw = outbound_setting_text(
                ui.get("empty_services_text")
                or feedback.NO_SERVICES_YET
            )
            await safe_edit_text(
                callback.message,
                f"{text}\n\n{EMPTY_LIST_HINT}" if allow_import else text,
                reply_markup=empty_services_keyboard(ui) if allow_import else kb.back_home(ui),
                **send_kw,
            )
        return
    if callback.message:
        from app.bot.nav_inline import services_list_keyboard, services_page

        page_index = page_number(callback.data)
        markup = services_list_keyboard(
            services,
            ui,
            reseller_capacity_label=reseller_label,
            allow_import=allow_import,
            page_index=page_index,
            frozen_ids=service_list.frozen_ids,
            held_ids=service_list.held_ids,
        )
        await safe_edit_text(
            callback.message,
            with_caption(screen_heading(ui, "c.services"), screen_caption(ui, "c.services"))
            + page_line(services_page(services, page_index)),
            reply_markup=markup,
        )


@router.callback_query(F.data == "svc:reseller")
async def svc_reseller_view(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    """Show reseller PG capacity + remaining volume under My Services."""
    from app.services.billing import is_payg
    from app.services.pg_admin_subscription import is_subscription_plan
    from app.services.reseller_access import load_reseller_my_service_profile
    from app.services.reseller_capacity import load_reseller_plan
    from app.services.reseller_service_card import (
        load_reseller_service_card,
        reseller_service_card_rich,
        reseller_service_card_text,
    )

    profile = await load_reseller_my_service_profile(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if profile is None:
        await callback.answer("سرویس نمایندگی شما پیدا نشد", show_alert=True)
        return
    await callback.answer()
    card = await load_reseller_service_card(session, profile)
    plan = await load_reseller_plan(session, profile)
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="🔄 به‌روزرسانی", callback_data="svc:reseller")],
    ]
    if plan is not None and is_subscription_plan(plan) and not is_payg(profile):
        rows.append(
            [InlineKeyboardButton(text="♻️ تمدید نمایندگی", callback_data="res:renew")]
        )
        rows.append(
            [InlineKeyboardButton(text="📦 بسته افزونه", callback_data="res:addons")]
        )
    rows.append([kb.back_button(await get_all_settings(session), "svc:list")])
    if callback.message:
        await safe_edit_text(
            callback.message,
            reseller_service_card_text(card),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
            rich_message=reseller_service_card_rich(card),
        )

async def _panel_user_is_gone(session: AsyncSession, svc: UserService) -> bool:
    """Confirm with the shop's own panel client; a subscription 404 alone can also be a rotated link."""
    return await refresh_service_presence(session, svc) == ABSENT


async def _show_missing_service(callback: CallbackQuery, svc: UserService, ui: dict) -> None:
    from app.bot.nav_inline import SERVICES_LIST_CALLBACK  # imported late: nav_inline imports this package

    if not callback.message:
        return
    text = format_message(
        text_html(ui, "service_card_title"),
        f"👤 <code>{html.escape(svc.pg_username or '—')}</code>\n\n📶 وضعیت: <b>{STATUS_LABEL}</b>\n\n{CUSTOMER_TEXT}",
    )
    rows = [[support_button(ui, callback_data=SUPPORT_HOME_CALLBACK)]]
    if shows_cancel_button(svc, ui):
        rows.append([InlineKeyboardButton(text="📝 درخواست لغو", callback_data=cancellation_screen.view_callback(svc.id))])
    rows.append([kb.back_button(ui, SERVICES_LIST_CALLBACK)])
    markup = InlineKeyboardMarkup(inline_keyboard=rows)
    await safe_edit_text(callback.message, text, reply_markup=markup)


async def _show_held_service(callback: CallbackQuery, svc: UserService, reason: str, ui: dict) -> None:
    """A service staff turned off: why, and that its time is kept; nothing else can be done here."""
    from app.bot.nav_inline import SERVICES_LIST_CALLBACK  # imported late: nav_inline imports this package

    if not callback.message:
        return
    body = held_card_text(svc.pg_username or "—", reason)
    rows = [
        [support_button(ui, callback_data=SUPPORT_HOME_CALLBACK)],
        [kb.back_button(ui, SERVICES_LIST_CALLBACK)],
    ]
    await safe_edit_text(
        callback.message, format_message(text_html(ui, "service_card_title"), body),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(F.data.startswith("svc:view:"))
async def svc_view(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
):
    await _open_service_card(callback, session, db_user, state, replace=False)


@router.callback_query(F.data.startswith(QR_BACK_PREFIX))
async def svc_qr_back(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
) -> None:
    """Back from the link card: the card is dropped and the service card is sent in its place."""
    await _open_service_card(callback, session, db_user, state, replace=True)


async def _open_service_card(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None,
    *,
    replace: bool,
) -> None:
    """Show the service card over the current screen, or, with ``replace``, drop that screen and send the card."""
    ui = await get_all_settings(session)
    svc_id = int(callback.data.split(":")[-1])
    svc = await session.get(UserService, svc_id)
    if not await customer_may_use_service(session, svc, db_user.id, current_shop_reseller_id()):
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    mark = (await hold_marks(session, [svc_id])).get(svc_id)
    if mark is not None:
        if replace and callback.message:
            await _drop_message(callback.message)
        await _show_held_service(callback, svc, mark.reason, ui)
        return
    await ensure_saved_link(session, svc)
    info = await fetch_live_service_info(svc, client_factory=get_pg)
    if info.get("error_code") == LINK_REFUSED_CODE and await refresh_saved_link(session, svc, info=info):
        info = await fetch_live_service_info(svc, client_factory=get_pg)
    if info.get("error_code") == LINK_REFUSED_CODE and await _panel_user_is_gone(session, svc):
        await _show_missing_service(callback, svc, ui)
        return
    if info.get("status") and "expire" in info:
        from app.services.bot_user_admin import sync_service_quota_cache
        sync_service_quota_cache(svc, info=info)
        if svc.panel_missing_at is not None:
            await record_presence(session, svc_id, PRESENT)
        await session.commit()
    # Display only, after the cache sync: saved values must never be written back as live.
    info = with_first_connection(period_view(with_stored_quota(info, svc), svc), svc)
    info.setdefault("username", svc.pg_username)
    info["display_name"] = getattr(svc, "display_name", None)
    connection = connection_lines_html(connection_rows(info))
    text = format_message(text_html(ui, "service_card_title"), service_card(info, connection_lines=connection))
    if callback.message:
        markup = service_card_keyboard(svc_id, ui, ended=await is_service_ended(session, svc))
        rich = build_service_card_rich(info, ui=ui) if shows_rich(ui, SERVICE_CARD) else None
        if replace:
            await _drop_message(callback.message)
            await answer_rich_or_text(callback.message, text, rich_message=rich, reply_markup=markup)
        else:
            await safe_edit_text(callback.message, text, reply_markup=markup, rich_message=rich)
    if state is not None:
        from app.bot import menu_nav as nav

        await state.update_data(**{nav.SERVICE_ID: svc_id})
        await nav.set_nav_level(state, nav.NAV_SERVICE, push=True)

@router.callback_query(F.data.startswith("guide:svc:"))
async def svc_guide(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    """Open per-platform guides when the catalog has entries; else plain guide_text."""
    from app.bot.handlers.guides import show_guides_list
    from app.services.connection_guides import get_connection_guides, guides_for_audience
    from app.services.rich_text import outbound_setting_text, rich_plain_text

    try:
        svc_id = int((callback.data or "").split(":")[-1])
    except (TypeError, ValueError):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    svc = await session.get(UserService, svc_id)
    if not await customer_may_use_service(session, svc, db_user.id, current_shop_reseller_id()):
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    items = guides_for_audience(await get_connection_guides(session), "user")
    if items:
        await show_guides_list(callback, session, db_user, svc_id=svc_id, audience="user")
        return
    ui = await get_all_settings(session)
    raw = ui.get("guide_text")
    if not rich_plain_text(raw).strip():
        raw = (
            feedback.GUIDE_TEXT_NOT_SET
        )
    text, send_kw = outbound_setting_text(raw, title="📘 آموزش اتصال")
    back = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                kb.back_button(ui, f"svc:view:{svc_id}")
            ]
        ]
    )
    await callback.answer()
    if callback.message:
        await safe_edit_text(callback.message, text, reply_markup=back, **send_kw)

@router.callback_query(F.data.startswith("svc:link:"))
async def svc_link(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    """The link and QR as one throwaway card in place of the current screen; its back button restores the service."""
    ui = await get_all_settings(session)
    svc_id = int(callback.data.split(":")[-1])
    svc = await session.get(UserService, svc_id)
    if not await customer_may_use_service(session, svc, db_user.id, current_shop_reseller_id()):
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    await refresh_saved_link(session, svc)
    url = svc.subscription_url or ""
    back = link_card_markup(svc_id, ui)
    if url:
        outcome = await send_link_card(callback.bot, db_user.telegram_id, url, ui, reply_markup=back)
        if outcome is RichDeliveryOutcome.SENT:
            await _drop_message(callback.message)
        if outcome is not RichDeliveryOutcome.REFUSED:
            return
    info = await fetch_live_service_info(svc, client_factory=get_pg)
    if url and await _send_link_photo(callback, svc, url, ui, info, chat_id=db_user.telegram_id, markup=back):
        await _drop_message(callback.message)
        return
    await _show_link_text(callback, svc, url, ui, info)


def link_card_markup(svc_id: int, ui: dict | None) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(ui, f"{QR_BACK_PREFIX}{svc_id}")]])


async def _send_link_photo(
    callback: CallbackQuery,
    svc: UserService,
    url: str,
    ui: dict,
    info: dict,
    *,
    chat_id: int,
    markup: InlineKeyboardMarkup,
) -> bool:
    """The QR photo with the link in its caption, for a client that refuses the rich card."""
    return await send_subscription_qr_photo(
        callback.bot,
        chat_id,
        url,
        ui,
        info=info if not info.get("error") else None,
        username=svc.pg_username,
        reply_markup=markup,
    )


async def _show_link_text(callback: CallbackQuery, svc: UserService, url: str, ui: dict, info: dict) -> None:
    """The link as text over the current screen, when there is no link or neither card could be sent."""
    from app.services.formatting import copyable
    from app.services.users import on

    sub_info = dict(info)
    parts = ["🔗 لینک و QR اشتراک"]
    if url and on(ui.get("show_sub_link_in_text", "1")):
        parts.append(copyable(url))
    elif not url:
        parts.append("لینک موجود نیست.")
    sub_info.setdefault("username", svc.pg_username)
    parts.append(service_card(period_view(sub_info, svc)))
    text = format_message("📱 اشتراک", "\n\n".join(parts))
    if callback.message:
        markup = InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(ui, f"svc:view:{svc.id}")]])
        await safe_edit_text(callback.message, text, reply_markup=markup)


async def _drop_message(message: Message | None) -> None:
    """Remove a screen being replaced; past Telegram's delete window it simply stays in the chat."""
    if message is None:
        return
    try:
        await message.delete()
    except TelegramAPIError:
        logger.warning("replaced screen not deleted", exc_info=True)


# Link photos sent before the back-button card carry this button; it still removes them.
@router.callback_query(F.data == QR_DELETE_CALLBACK)
async def svc_qr_delete(callback: CallbackQuery) -> None:
    """Remove the QR photo the button sits on; past Telegram's delete window the customer is told why not."""
    skip_sweep()
    if callback.message is None:
        await callback.answer()
        return
    forget_single_message(callback.message, bot=getattr(callback, "bot", None))
    try:
        await callback.message.delete()
    except TelegramAPIError:
        logger.warning("QR message delete failed", exc_info=True)
        await callback.answer(QR_DELETE_TOO_OLD, show_alert=True)
        return
    await callback.answer()

@router.callback_query(F.data.startswith("svc:wg:"))
async def svc_wireguard(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    try:
        svc_id = int((callback.data or "").split(":")[-1])
    except (TypeError, ValueError):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    svc = await session.get(UserService, svc_id)
    if not await customer_may_use_service(session, svc, db_user.id, current_shop_reseller_id()):
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await refresh_saved_link(session, svc)
    fetched = await fetch_wireguard(
        absolutize_subscription_url(svc.subscription_url) or svc.subscription_url,
        username=svc.pg_username,
    )
    if not fetched.files:
        await callback.answer(WIREGUARD_NOT_READY.get(fetched.reason, WIREGUARD_NONE), show_alert=True)
        return
    if await send_wireguard_files(callback.bot, db_user.telegram_id, fetched):
        await callback.answer()
    else:
        await callback.answer(WIREGUARD_SEND_FAILED, show_alert=True)

LINKED_NOT_RENEWABLE = "سرویس متصل‌شده فقط مشاهده است؛ تمدید از این مسیر ممکن نیست"
RENEWAL_HINT = "پلن تمدید را انتخاب کنید:"
RENEWAL_GROUPED_HINT = "پلن فعلی را تمدید کنید یا از دسته‌ها پلن دیگری انتخاب کنید:"


async def _renewable_service(callback: CallbackQuery, session: AsyncSession, db_user: BotUser, svc_id: int) -> UserService | None:
    """The customer's own service on this bot, when it can be renewed; otherwise answers why not."""
    svc = await session.get(UserService, svc_id)
    if not await customer_may_use_service(session, svc, db_user.id, current_shop_reseller_id()):
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return None
    if (svc.remark or "").strip() == "linked":
        await callback.answer(LINKED_NOT_RENEWABLE, show_alert=True)
        return None
    return svc


async def _renewal_choices(session: AsyncSession, svc: UserService) -> tuple[RenewalChoices, dict]:
    """The shop's renewable plans grouped like the shop, and its categories by id (for icons)."""
    return await load_renewal_choices(session, svc), await shop_category_map(session)


@router.callback_query(F.data.startswith("svc:renew:"))
async def svc_renew(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    try:
        svc_id = int((callback.data or "").split(":")[-1])
    except ValueError:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    svc = await _renewable_service(callback, session, db_user, svc_id)
    if svc is None:
        return
    choices, categories = await _renewal_choices(session, svc)
    ui = await get_all_settings(session)
    if not choices.options:
        await callback.answer(renewal_unavailable_text(ui), show_alert=True)
        return
    await callback.answer()
    hint = RENEWAL_GROUPED_HINT if choices.categories and choices.current else RENEWAL_HINT
    described = [*choices.categories, choices.current] if choices.categories and choices.current else (choices.categories or choices.options)
    suggestion = await renewal_suggestion(
        session, svc, choices, ui, read_info=partial(fetch_live_service_info, client_factory=get_pg)
    )
    if suggestion is not None:
        hint = f"{suggestion.reason}\n\n{hint}"
    if callback.message:
        await safe_edit_text(
            callback.message,
            with_descriptions(html.escape(hint), described),
            reply_markup=renewal_keyboard(
                svc_id, choices, ui, categories, suggested=suggestion.plan if suggestion else None,
                plan_change=await may_change_plan(session, svc, ui),
            ),
        )


@router.callback_query(F.data.regexp(r"^svc:renewcat:\d{1,10}:(\d{1,10}|none)$"))
async def svc_renew_category(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    _, _, svc_raw, cat_raw = (callback.data or "").split(":")
    svc = await _renewable_service(callback, session, db_user, int(svc_raw))
    if svc is None:
        return
    choices, categories = await _renewal_choices(session, svc)
    category = None if cat_raw == OTHER_CATEGORY_CODE else choices.category(int(cat_raw))
    plans = choices.in_category(None if category is None else int(category.id))
    # Only a category this shop lists for renewal opens; another shop's or an empty one does not.
    if (cat_raw != OTHER_CATEGORY_CODE and category is None) or not plans:
        await callback.answer(feedback.NO_PLANS_IN_CATEGORY, show_alert=True)
        return
    await callback.answer()
    ui = await get_all_settings(session)
    title = OTHER_CATEGORY_LABEL if category is None else kb._category_button_label(category)
    if callback.message:
        await safe_edit_text(
            callback.message,
            format_message(title, with_descriptions(RENEWAL_HINT, plans)),
            reply_markup=renewal_category_keyboard(svc.id, plans, choices, ui, categories),
        )


@router.callback_query(F.data.startswith("svc:renewpay:"))
async def svc_renew_preview(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext
):
    from app.services.service_renewals import preview_renewal

    _, _, svc_id, plan_id = callback.data.split(":")
    svc = await session.get(UserService, int(svc_id))
    plan = await get_catalog_plan(session, int(plan_id))
    if not plan or not await customer_may_use_service(session, svc, db_user.id, current_shop_reseller_id()):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    try:
        preview = await preview_renewal(session, user_id=db_user.id, service=svc, plan=plan)
    except Exception as exc:
        await callback.answer(user_safe_error(exc), show_alert=True)
        return
    await state.update_data(renewal_preview={
        "service_id": svc.id, "plan_id": plan.id, "price": preview["price"], "terms": preview["terms"], "request_key": preview["request_key"],
    })
    # Warnings first: a plan that drops the remaining quota must be read before the numbers.
    warnings = [*preview["warnings"], ""] if preview["warnings"] else []
    lines = [f"پلن: {plan.name}", *warnings, *preview["lines"], "", preview["notice"]]
    quote, currency = displayed_quote(plan), get_settings().currency
    rich = None
    if shows_rich(await get_all_settings(session), SERVICE_CARD):
        rich = build_renewal_preview_rich(
            plan_name=plan.name, rows=preview["rows"], warnings=preview["warnings"], notice=preview["notice"],
            quote=quote, currency=currency,
        )
    if callback.message:
        await safe_edit_text(
            callback.message, format_message("🔄 پیش‌نمایش تمدید", html.escape("\n".join(lines)) + "\nمبلغ: " + price_html(quote, currency)),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="تأیید و ادامه", callback_data=f"svc:renewconfirm:{svc.id}:{plan.id}")],
                [InlineKeyboardButton(text="انتخاب پلن دیگر", callback_data=f"svc:renew:{svc.id}")],
            ]),
            rich_message=rich,
        )
    await callback.answer()

@router.callback_query(F.data.startswith("svc:renewconfirm:"))
async def svc_renew_pay(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    ui = await get_all_settings(session)
    _, _, svc_id, plan_id = callback.data.split(":")
    svc = await session.get(UserService, int(svc_id))
    plan = await get_catalog_plan(session, int(plan_id))
    if not plan or not await customer_may_use_service(session, svc, db_user.id, current_shop_reseller_id()):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    if (svc.remark or "").strip() == "linked":
        await callback.answer(LINKED_NOT_RENEWABLE, show_alert=True)
        return
    if sale_price(plan) > 0 and not kb.any_checkout_method_enabled(ui):
        await callback.answer(feedback.NO_PAYMENT_METHOD, show_alert=True)
        return

    from app.services.orders import renew_service_with_plan
    from app.services.service_renewals import preview_terms_match

    try:
        quote = (await state.get_data()).get("renewal_preview") or {}
        expected = {"service_id": svc.id, "plan_id": plan.id, "price": sale_price(plan)}
        stale = any(quote.get(k) != v for k, v in expected.items()) or not preview_terms_match(quote.get("terms"), plan)
        if not quote.get("request_key") or stale:
            raise ValueError("پلن تغییر کرده یا پیش‌نمایش معتبر نیست؛ دوباره پلن تمدید را انتخاب کنید")
        order = await renew_service_with_plan(
            session,
            user_id=db_user.id,
            service=svc,
            plan=plan,
            request_key=quote["request_key"],
            expected_price=quote["price"],
            expected_terms=quote["terms"],
        )
        await state.update_data(renewal_preview=None)
    except Exception as e:
        await callback.answer(user_safe_error(e), show_alert=True)
        return

    await callback.answer()

    if order.amount <= 0:
        from app.services.orders import pay_with_wallet

        try:
            order = await pay_with_wallet(session, order, db_user)
        except Exception as e:
            if callback.message:
                await safe_edit_text(
                    callback.message,
                    f"❌ {user_safe_error(e)}",
                    reply_markup=service_back_markup(svc.id, ui),
                )
            return
        if callback.message:
            await safe_edit_text(callback.message, 
                format_message("✅ تمدید رایگان", f"سفارش #{order.id}"),
                reply_markup=service_back_markup(svc.id, ui),
            )
            keep_message(callback.message)
        return

    summary = format_message(
        f"🔄 تمدید — سفارش #{order.id}",
        f"مبلغ: <b>{format_toman(order.amount, get_settings().currency)}</b>",
    )
    if callback.message:
        from app.bot.menu_nav import present_order_pay

        await present_order_pay(
            callback.message,
            session,
            db_user,
            order.id,
            state=state,
            summary=summary,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )

@router.callback_query(F.data.startswith("svc:addon:"))
async def svc_addon(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser
):
    """Type picker, then packs of one kind for an owned service.

    Callbacks: ``svc:addon:{svc_id}`` (kinds) or ``svc:addon:{svc_id}:{kind}``.
    With a single available kind, skip the picker and open that list.
    """
    from app.services.service_addons import (
        available_addon_kinds_for_service,
        kind_label,
        list_packs_for_service,
        pack_purchase_button_text,
    )

    ui = await get_all_settings(session)
    parts = (callback.data or "").split(":")
    # svc:addon:{svc_id} or svc:addon:{svc_id}:{kind}
    if len(parts) < 3 or not parts[2].isdigit():
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    svc_id = int(parts[2])
    kind_filter = parts[3] if len(parts) > 3 else None
    if kind_filter is not None and kind_filter not in ("volume", "duration"):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    svc = await session.get(UserService, svc_id)
    if not await customer_may_use_service(session, svc, db_user.id, current_shop_reseller_id()):
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    if (svc.remark or "").strip() == "linked":
        await callback.answer(
            "سرویس متصل‌شده فقط مشاهده است؛ خرید افزونه ممکن نیست",
            show_alert=True,
        )
        return

    svc_label = html.escape((svc.pg_username or svc.remark or f"#{svc_id}").strip())

    if kind_filter is None:
        kinds = await available_addon_kinds_for_service(session, svc)
        if not kinds:
            await callback.answer(
                NO_PACKS,
                show_alert=True,
            )
            return
        if len(kinds) == 1:
            kind_filter = kinds[0]
        else:
            await callback.answer()
            rows: list[list[InlineKeyboardButton]] = []
            if "volume" in kinds:
                rows.append(
                    [
                        InlineKeyboardButton(
                            text="📦 افزایش حجم",
                            callback_data=f"svc:addon:{svc_id}:volume",
                        )
                    ]
                )
            if "duration" in kinds:
                rows.append(
                    [
                        InlineKeyboardButton(
                            text="⏱ افزایش زمان",
                            callback_data=f"svc:addon:{svc_id}:duration",
                        )
                    ]
                )
            rows.append([kb.back_button(ui, f"svc:view:{svc_id}")])
            if callback.message:
                await safe_edit_text(
                    callback.message,
                    format_message(
                        f"➕ افزایش سرویس {svc_label}",
                        "نوع بسته را انتخاب کنید.",
                    ),
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
                )
            return

    packs = await list_packs_for_service(
        session, svc, active_only=True, kind=kind_filter
    )
    if not packs:
        await callback.answer(
            NO_PACKS_OF_KIND.format(kind=kind_label(kind_filter)),
            show_alert=True,
        )
        return
    await callback.answer()
    categories = await shop_category_map(session)
    currency = get_settings().currency
    rows = []
    for p in packs:
        style = normalize_style(getattr(p, "button_style", None) or "") or None
        kwargs: dict = {
            "text": pack_purchase_button_text(
                p, price_text=format_toman(sale_price(p), currency)
            ),
            "callback_data": f"svc:addonpay:{svc_id}:{p.id}",
            "icon_custom_emoji_id": kb.category_icon_for(p, categories),
        }
        if style:
            kwargs["style"] = style
        rows.append([InlineKeyboardButton(**kwargs)])
    kinds_available = await available_addon_kinds_for_service(session, svc)
    if len(kinds_available) > 1:
        rows.append(
            [
                InlineKeyboardButton(
                    text="◀️ انتخاب نوع بسته",
                    callback_data=f"svc:addon:{svc_id}",
                )
            ]
        )
    rows.append([kb.back_button(ui, f"svc:view:{svc_id}")])
    title = f"افزایش {kind_label(kind_filter)} سرویس {svc_label}"
    body = "یک بسته انتخاب کنید؛ پس از پرداخت به همین سرویس اضافه می‌شود."
    if callback.message:
        await safe_edit_text(
            callback.message,
            format_message(f"➕ {title}", body),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )

@router.callback_query(F.data.startswith("svc:addonpay:"))
async def svc_addon_pay(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    ui = await get_all_settings(session)
    parts = (callback.data or "").split(":")
    if len(parts) < 4 or not parts[2].isdigit() or not parts[3].isdigit():
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    svc_id = int(parts[2])
    pack_id = int(parts[3])
    svc = await session.get(UserService, svc_id)
    from app.db.models import ServiceAddonPack
    from app.services.service_addons import (
        amount_label,
        assert_pack_sale_open,
        create_addon_order,
        kind_label,
        pack_matches_shop,
    )
    from app.services.users import current_shop_reseller_id

    pack = await session.get(ServiceAddonPack, pack_id)
    if not pack or not await customer_may_use_service(session, svc, db_user.id, current_shop_reseller_id()):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    if not pack_matches_shop(pack, current_shop_reseller_id()):
        await callback.answer("این بسته در این فروشگاه نیست", show_alert=True)
        return
    await quote_product(session, pack, shop_id=current_shop_reseller_id())
    if sale_price(pack) > 0 and not kb.any_checkout_method_enabled(ui):
        await callback.answer(feedback.NO_PAYMENT_METHOD, show_alert=True)
        return
    try:
        await assert_pack_sale_open(session, svc, shop_id=current_shop_reseller_id())
        order = await create_addon_order(
            session, user_id=db_user.id, service=svc, pack=pack
        )
    except Exception as e:
        await callback.answer(user_safe_error(e), show_alert=True)
        return
    await callback.answer()

    if order.amount <= 0:
        from app.services.orders import mark_order_free_paid, revert_failed_free_delivery
        from app.services.service_addons import apply_service_addon

        await mark_order_free_paid(session, order, db_user.id)
        try:
            order = await apply_service_addon(session, order)
        except Exception as e:
            try:
                await revert_failed_free_delivery(session, order)
            except Exception:
                logger.debug("svc_addon_pay: ignored failure", exc_info=True)
            if callback.message:
                await safe_edit_text(
                    callback.message,
                    f"❌ {user_safe_error(e)}",
                    reply_markup=service_back_markup(svc.id, ui),
                )
            return
        if callback.message:
            await safe_edit_text(
                callback.message,
                format_message(
                    "✅ افزونه رایگان",
                    f"سفارش #{order.id}\n{kind_label(pack.kind)}: +{amount_label(pack)}",
                ),
                reply_markup=service_back_markup(svc.id, ui),
            )
            keep_message(callback.message)
        return

    summary = format_message(
        f"➕ افزونه — سفارش #{order.id}",
        f"{html.escape(pack.name)}\n"
        f"{kind_label(pack.kind)}: +{amount_label(pack)}\n"
        f"مبلغ: {price_html(displayed_quote(pack), get_settings().currency)}",
    )
    if callback.message:
        from app.bot.menu_nav import present_order_pay

        await present_order_pay(
            callback.message,
            session,
            db_user,
            order.id,
            state=state,
            summary=summary,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )

@router.callback_query(F.data.startswith("svc:more:"))
async def svc_more(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    try:
        svc_id = int((callback.data or "").rsplit(":", 1)[-1])
    except ValueError:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    svc = await session.get(UserService, svc_id)
    if not await customer_may_use_service(session, svc, db_user.id, current_shop_reseller_id()):
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    ui = await get_all_settings(session)
    has_wireguard, proxies = await asyncio.gather(
        service_has_wireguard(pg_user_id=svc.pg_user_id, username=svc.pg_username),
        service_telegram_proxies(svc.subscription_url),
    )
    options = await _more_options(session, svc, ui, wireguard=has_wireguard, telegram_proxy=bool(proxies))
    label = html.escape(service_label(svc) or f"#{svc_id}")
    if callback.message:
        await safe_edit_text(
            callback.message,
            format_message("⚙️ گزینه‌های بیشتر", f"سرویس <b>{label}</b>"),
            reply_markup=service_more_keyboard(svc_id, ui, options=options),
        )


@router.callback_query(F.data.startswith("svc:delask:"))
async def svc_delete_ask(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser
):
    svc_id = int(callback.data.split(":")[-1])
    svc = await session.get(UserService, svc_id)
    if not await customer_may_use_service(session, svc, db_user.id, current_shop_reseller_id()):
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await callback.answer()
    label = html.escape(svc.pg_username or f"#{svc_id}")
    external = is_external_service(svc)
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="بله، از لیست من حذف شود" if external else "🗑 بله، حذف شود",
                    callback_data=f"svc:del:{svc_id}",
                ),
                InlineKeyboardButton(
                    text="انصراف",
                    callback_data=more_callback(svc_id),
                ),
            ]
        ]
    )
    if callback.message:
        await safe_edit_text(
            callback.message,
            format_message(
                "⚠️ حذف سرویس",
                (
                    f"سرویس <b>{label}</b> از لیست شما حذف شود؟\n"
                    "فقط از این ربات جدا می‌شود؛ سرویس و لینک اشتراک آن سر جایش می‌ماند "
                    "و می‌توانید دوباره اضافه‌اش کنید."
                    if external
                    else f"سرویس <b>{label}</b> برای همیشه حذف شود؟\n"
                    "لینک اشتراک از کار می‌افتد و برگشت‌ناپذیر است."
                ),
            ),
            reply_markup=markup,
        )

@router.callback_query(F.data.startswith("svc:del:"))
async def svc_delete(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    # Match svc:del:{id} only — not svc:delask:
    parts = (callback.data or "").split(":")
    if len(parts) != 3 or parts[1] != "del":
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    svc_id = int(parts[2])
    svc = await session.get(UserService, svc_id)
    if not await customer_may_use_service(session, svc, db_user.id, current_shop_reseller_id()):
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    from app.services.bot_user_admin import admin_delete_service

    # Linked or imported services were not created by the bot: removing them only detaches
    # them from the list and never deletes the underlying PasarGuard user.
    delete_pg = not is_external_service(svc)
    try:
        await admin_delete_service(session, svc, delete_pg=delete_pg)
    except Exception as e:
        await callback.answer(user_safe_error(e, limit=160), show_alert=True)
        return
    await callback.answer(
        feedback.CONNECTION_DELETED if not delete_pg else "سرویس حذف شد",
        show_alert=True,
    )
    if state is not None:
        from app.bot import menu_nav as nav

        data = await state.get_data()
        if int(data.get(nav.SERVICE_ID) or 0) == svc_id:
            await state.update_data(**{nav.SERVICE_ID: None})
    if callback.message:
        done = format_message("✅ حذف شد", f"سرویس #{svc_id} حذف شد.")
        await safe_edit_text(
            callback.message,
            done,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(await get_all_settings(session), "svc:list")]]),
        )
        _ = (is_reseller_bot, reseller_owner_id)


def _register_services_cancel_codes() -> None:
    from app.bot.nav_input import CancelEntry, register_cancel_code

    async def _reopen_cancel_panel(message, session, db_user, state, **_kw):
        from app.bot.nav_inline import present_inline_only

        data = await state.get_data()
        service_id = int(data.get("cancellation_service_id") or 0)
        back = InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(await get_all_settings(session), "svc:list")]])
        if not service_id:
            await present_inline_only(message, text="این سرویس پیدا نشد.", inline=back)
            return
        try:
            text, markup = await _cancellation_offer_view(session, db_user, service_id)
        except ValueError as exc:
            await present_inline_only(message, text=domain_error_text(exc), inline=back)
            return
        await present_inline_only(message, text=text, inline=markup)

    register_cancel_code("svc_cnl", CancelEntry(reopen=_reopen_cancel_panel))


_register_services_cancel_codes()
