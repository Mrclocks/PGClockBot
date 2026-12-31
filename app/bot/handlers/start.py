from __future__ import annotations

import html
import re

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.chat_cleanup import note_throwaway, replace_home
from app.bot.chat_screen import fresh_keyboard
from app.bot.entry_gate import run_entry_gate
from app.bot.import_prompt import send_import_prompt, should_offer_import
from app.bot.nav_input import delete_user_message
from app.bot.share_start import open_shared_target
from app.bot.tg_utils import safe_edit_text
from app.bot.verbatim_input import NotVerbatimTextInput
from app.db.models import BotUser, UserService
from app.services.broadcast_failures import mark_reachable
from app.services.formatting import service_card
from app.services.referral_registration import referral_from_start_payload
from app.services.referral_scope import is_referral_of_shop
from app.services.share_links import PAYLOAD_KEY as SHARE_PAYLOAD_KEY, parse_share_payload
from app.services.service_import_offer import is_offer_dismissed
from app.services.trial_offer import may_offer_trial, offerable_trial_plans, shows_trial_in_offer
from app.services.service_scope import customer_may_use_service, list_customer_services, shop_services_clause
from app.services.users import current_shop_reseller_id, get_all_settings, on
from app.services.message_variables import DOMAIN_USER
from app.services import bot_feedback_texts as feedback
import logging

logger = logging.getLogger(__name__)

router = Router(name="start")

async def _has_services(session: AsyncSession, user_id: int) -> bool:
    result = await session.execute(
        select(UserService.id)
        .where(UserService.bot_user_id == user_id, shop_services_clause(current_shop_reseller_id()))
        .limit(1)
    )
    return result.scalar_one_or_none() is not None

async def render_home(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    *,
    notice: str | None = None,
    seed_reply_kb: bool = False,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
    ui: dict | None = None,
    effective_role: str | None = None,
):
    from app.services.formatting import format_message
    from app.services.reseller_access import effective_menu_role

    if ui is None:
        ui = await get_all_settings(session)
    # Dedicated reseller bot: owner + bot_admin_ids → reseller panel;
    # platform admins/other resellers → shop user menu.
    # Main bot: resellers see user menu + credentials (no full panel).
    if effective_role is None:
        effective_role = await effective_menu_role(
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
    if effective_role == "user" and await run_entry_gate(
        message, session, db_user, ui=ui, shop_id=reseller_owner_id if is_reseller_bot else None
    ):
        return

    from app.services.rich_text import outbound_setting_text, rich_plain_text

    home_send_kw: dict = {}
    offer_import = False
    offer_trial = False
    has_services = False
    # An empty «نام فروشگاه» means no title line at all, for staff as for customers.
    if effective_role == "admin":
        from app.bot.menu_nav import build_main_reply_keyboard

        text, home_send_kw = outbound_setting_text(
            "پنل مدیریت فروشگاه\nاز منوی زیر گزینه را انتخاب کنید.",
            title_raw=ui.get("shop_title") or "",
        )
        reply_kb, ui, _ = await build_main_reply_keyboard(
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
            ui=ui,
        )
    elif effective_role == "reseller" and is_reseller_bot:
        from app.services.reseller_access import load_reseller_actor

        _, profile = await load_reseller_actor(
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        text, home_send_kw = outbound_setting_text(
            "پنل مدیریت فروشگاه شما\nاز منوی زیر گزینه را انتخاب کنید.\n"
            "برای دیدن منوی مشتری: «پیش‌نمایش منوی کاربر».",
            title_raw=ui.get("shop_title") or "",
        )
        reply_kb = kb.reseller_hub_main_keyboard(profile, ui)
    else:
        # Must go through build_main_reply_keyboard so reseller_apply / flags
        # match heal/home paths (direct main_reply_keyboard defaults apply off).
        from app.bot.menu_nav import build_main_reply_keyboard

        welcome = ui.get("welcome_text", "")
        shop_title_raw = ui.get("shop_title", "")
        title_plain = rich_plain_text(shop_title_raw)
        try:
            text, home_send_kw = outbound_setting_text(
                welcome,
                title_raw=shop_title_raw or "",
                domain=DOMAIN_USER,
                user_name=db_user.full_name or "دوست عزیز",
                user_id=getattr(db_user, "telegram_id", "") or "",
                username=(f"@{db_user.username}" if getattr(db_user, "username", None) else ""),
                shop_title=title_plain or "",
            )
        except Exception:
            text = format_message(title_plain or "", rich_plain_text(welcome))
            home_send_kw = {}
        reply_kb, ui, _ = await build_main_reply_keyboard(
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
            ui=ui,
        )
        has_services = await _has_services(session, int(db_user.id))
        offer_trial = (
            shows_trial_in_offer(ui)
            and await may_offer_trial(session, ui, int(db_user.id))
            and bool(await offerable_trial_plans(session, ui, int(db_user.id)))
        )
        offer_import = should_offer_import(
            ui,
            has_services=has_services,
            dismissed=await is_offer_dismissed(session, int(db_user.id), current_shop_reseller_id()),
            trial_available=offer_trial,
        )

    # Home is a fresh start: a new welcome with the menu at the bottom; the older welcome and
    # every temporary message go, records (deliveries, receipts, configs) stay. A notice (a
    # cancel or an outcome) rides at the end of the welcome instead of being its own message.
    if notice:
        text = f"{text}\n\n{_notice_for(notice, home_send_kw)}"
    with fresh_keyboard():
        home = await message.answer(text, reply_markup=reply_kb, **home_send_kw)
    await replace_home(home, sweep=True)
    if offer_import:
        await send_import_prompt(message, ui, trial_available=offer_trial, has_services=has_services)
    _ = seed_reply_kb


def _notice_for(notice: str, send_kw: dict) -> str:
    """The notice as the welcome expects it: HTML, or plain text when the welcome uses entities."""
    if send_kw.get("parse_mode", "HTML") is None:
        return html.unescape(re.sub(r"<[^>]+>", "", notice))
    return notice


async def seed_main_reply_kb(message: Message, reply_kb, *, tip: str = "·") -> None:
    """Legacy helper for non-home paths that still need a lasting ReplyKeyboard."""
    from app.bot.tg_utils import attach_reply_keyboard
    from app.bot.nav_inline import is_filler_chrome_text

    body = (tip or "").strip()
    if is_filler_chrome_text(body) or body.startswith("⌨️"):
        body = "منوی اصلی"
    await replace_home(await attach_reply_keyboard(message, reply_kb, text=body))

@router.message(F.text.func(kb.is_restart_text), NotVerbatimTextInput())
async def cmd_restart(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    """Home / legacy «شروع مجدد» — always restore main reply keyboard."""
    await state.clear()
    await render_home(
        message,
        session,
        db_user,
        seed_reply_kb=True,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )

@router.message(CommandStart())
async def cmd_start(
    message: Message,
    command: CommandObject,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    await state.clear()
    # Someone who blocked this bot or never started it is reachable again; group messages include them.
    await mark_reachable(session, user_id=db_user.id, shop_id=reseller_owner_id if is_reseller_bot else None)
    # The typed /start goes with the next home, like a menu tap.
    note_throwaway(message)
    args = (command.args or "").strip()
    if referral_from_start_payload(args) is not None:
        await message.answer(
            # A referral made in another bot is not this shop's to confirm.
            "کد دعوت ثبت شد ✅" if is_referral_of_shop(db_user, reseller_owner_id) else "به ربات خوش آمدید."
        )
    ui = await get_all_settings(session)
    channels = []
    force_entries: list = []
    try:
        from app.services.users import parse_force_join_channels, parse_force_join_entries

        raw_fj = ui.get("force_join_channel")
        force_entries = parse_force_join_entries(raw_fj)
        channels = parse_force_join_channels(raw_fj)
    except Exception:
        ch = (ui.get("force_join_channel") or "").strip()
        channels = [ch] if ch else []
        force_entries = []
    enabled = ui.get("force_join_enabled")
    from app.bot.middlewares import (
        check_force_join_all,
        clear_force_join_member_cache,
        force_join_block_outbound,
    )
    from app.services.reseller_access import effective_menu_role

    role_for_force = await effective_menu_role(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if on(enabled) and channels and role_for_force == "user":
        # Always re-check on /start (drop stale negative cache)
        clear_force_join_member_cache(int(db_user.telegram_id))
        missing, unverified = await check_force_join_all(
            message.bot, int(db_user.telegram_id), channels, entries=force_entries
        )
        if missing or unverified:
            fj_text, fj_kw = force_join_block_outbound(
                missing, unverified, custom=ui.get("force_join_msg")
            )
            await message.answer(
                fj_text,
                reply_markup=kb.force_join_inline_keyboard(
                    ui.get("force_join_channel"), ui=ui, channels=channels
                ),
                **fj_kw,
            )
            return
    # Entry terms gate (after force-join, before welcome/menu)
    from app.services.terms import needs_entry_gate
    from app.bot.handlers.terms import show_terms_prompt

    entry_prompt = await needs_entry_gate(
        session,
        db_user,
        ui,
        menu_role=role_for_force,
        reseller_owner_id=reseller_owner_id,
    )
    if entry_prompt is not None:
        await show_terms_prompt(message, entry_prompt, ui)
        return
    # Deep links below skip render_home, so admin approval is checked here as well.
    if role_for_force == "user" and await run_entry_gate(
        message, session, db_user, ui=ui, shop_id=reseller_owner_id if is_reseller_bot else None
    ):
        return
    if args.startswith("sub_"):
        token = args[4:].strip()
        await _link_subscription(
            message,
            session,
            db_user,
            token,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    if await _handle_start_deeplink(
        message,
        session,
        db_user,
        state,
        args,
        ui=ui,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
        effective_role=role_for_force,
    ):
        return
    await render_home(
        message,
        session,
        db_user,
        seed_reply_kb=True,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
        ui=ui,
        effective_role=role_for_force,
    )

async def _handle_start_deeplink(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    args: str,
    *,
    ui: dict,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
    effective_role: str | None = None,
) -> bool:
    """Handle UX20 deep-links. Returns True if payload was consumed."""
    raw = (args or "").strip()
    if not raw or raw.startswith("ref_") or raw.startswith("sub_"):
        return False
    key = raw.split("_", 1)[0].lower()
    rest = raw[len(key) + 1 :] if "_" in raw else ""

    if key == SHARE_PAYLOAD_KEY:
        target = parse_share_payload(raw)
        if target is None:
            return False
        await render_home(
            message,
            session,
            db_user,
            seed_reply_kb=True,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
            ui=ui,
            effective_role=effective_role,
        )
        await open_shared_target(
            message, session, db_user, target=target, shop_id=reseller_owner_id if is_reseller_bot else None
        )
        return True

    if key == "tr" and rest:
        from app.bot.handlers.service_transfer import present_transfer_offer

        await present_transfer_offer(message, session, db_user, rest)
        return True

    if key == "wallet":
        from app.bot.handlers.reply_nav import open_wallet_home

        await render_home(
            message,
            session,
            db_user,
            seed_reply_kb=True,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
            ui=ui,
            effective_role=effective_role,
        )
        await open_wallet_home(message, session, db_user, state, push=True)
        return True

    if key == "support":
        from app.bot.handlers.reply_nav import open_support_home

        await render_home(
            message,
            session,
            db_user,
            seed_reply_kb=True,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
            ui=ui,
            effective_role=effective_role,
        )
        await open_support_home(
            message,
            session,
            db_user,
            state,
            push=True,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return True

    if key == "gift":
        from app.bot.handlers.wallet import prompt_gift_code, redeem_gift_for_user

        code = rest.strip() or ""
        # Allow /start gift_CODE as well as bare gift
        if code:
            await redeem_gift_for_user(
                message,
                session,
                db_user,
                code,
                state=state,
                is_reseller_bot=is_reseller_bot,
                reseller_owner_id=reseller_owner_id,
            )
        else:
            await prompt_gift_code(message, state, session)
        return True

    if key == "renew":
        await _deeplink_renew(
            message,
            session,
            db_user,
            state,
            svc_id=int(rest) if rest.isdigit() else None,
            ui=ui,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
            effective_role=effective_role,
        )
        return True

    if key == "config":
        await _deeplink_config(
            message,
            session,
            db_user,
            state,
            svc_id=int(rest) if rest.isdigit() else None,
            ui=ui,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
            effective_role=effective_role,
        )
        return True

    return False

async def _deeplink_renew(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    *,
    svc_id: int | None,
    ui: dict,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
    effective_role: str | None = None,
) -> None:
    from app.bot.handlers.reply_nav import open_services_list
    from app.bot.handlers.services import svc_renew
    from app.bot.handlers.reply_nav import _SoftCallback

    await render_home(
        message,
        session,
        db_user,
        seed_reply_kb=True,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
        ui=ui,
        effective_role=effective_role,
    )
    if svc_id is None:
        # Pick latest service when payload is bare "renew"
        latest = await list_customer_services(session, db_user.id, current_shop_reseller_id(), limit=1)
        row = latest[0] if latest else None
        if not row:
            await open_services_list(
                message,
                session,
                db_user,
                is_reseller_bot=is_reseller_bot,
                reseller_owner_id=reseller_owner_id,
            )
            await message.answer("سرویسی برای تمدید ندارید — از فروشگاه خرید کنید.")
            return
        svc_id = int(row.id)
    svc = await session.get(UserService, int(svc_id))
    if not await customer_may_use_service(session, svc, db_user.id, current_shop_reseller_id()):
        await open_services_list(
            message,
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        await message.answer("سرویس پیدا نشد — از لیست یکی را انتخاب کنید.")
        return
    bubble = await message.answer("🔄 تمدید سرویس…")
    cb = _SoftCallback(bubble, f"svc:renew:{svc_id}")
    try:
        await svc_renew(cb, session, db_user)
    except Exception:
        from app.bot.menu_nav import build_main_reply_keyboard

        main_kb, _, _ = await build_main_reply_keyboard(
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
            ui=ui,
        )
        await message.answer(
            "برای تمدید از «سرویس‌های من» استفاده کنید.",
            reply_markup=main_kb,
        )

async def _deeplink_config(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    *,
    svc_id: int | None,
    ui: dict,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
    effective_role: str | None = None,
) -> None:
    from app.bot.handlers.reply_nav import open_services_list, _SoftCallback
    from app.bot.handlers.services import svc_link

    await render_home(
        message,
        session,
        db_user,
        seed_reply_kb=True,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
        ui=ui,
        effective_role=effective_role,
    )
    if svc_id is None:
        latest = await list_customer_services(session, db_user.id, current_shop_reseller_id(), limit=1)
        row = latest[0] if latest else None
        if not row:
            await open_services_list(
                message,
                session,
                db_user,
                is_reseller_bot=is_reseller_bot,
                reseller_owner_id=reseller_owner_id,
            )
            await message.answer("سرویسی ندارید — پس از خرید، کانفیگ اینجا ارسال می‌شود.")
            return
        svc_id = int(row.id)
    svc = await session.get(UserService, int(svc_id))
    if not await customer_may_use_service(session, svc, db_user.id, current_shop_reseller_id()):
        await open_services_list(
            message,
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        await message.answer("سرویس پیدا نشد — از لیست یکی را انتخاب کنید.")
        return
    bubble = await message.answer("📱 ارسال کانفیگ…")
    cb = _SoftCallback(bubble, f"svc:link:{svc_id}")
    try:
        await svc_link(cb, session, db_user)
    except Exception:
        from app.bot.menu_nav import build_main_reply_keyboard

        main_kb, _, _ = await build_main_reply_keyboard(
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
            ui=ui,
        )
        await message.answer(
            "برای دریافت لینک/QR از «سرویس‌های من» استفاده کنید.",
            reply_markup=main_kb,
        )

@router.callback_query(F.data == "forcejoin:nolink")
async def cb_force_join_nolink(callback: CallbackQuery):
    """Private channel saved without an invite URL — cannot open a join button."""
    await callback.answer(
        "لینک دعوت کانال در تنظیمات ذخیره نشده. ادمین باید لینک t.me/+… را وارد کند.",
        show_alert=True,
    )

@router.callback_query(F.data == "forcejoin:check")
async def cb_force_join_check(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    """Re-verify required channel membership after the user taps «عضو شدم»."""
    from app.bot.middlewares import (
        check_force_join_all,
        clear_force_join_member_cache,
        force_join_block_outbound,
    )
    from app.services.reseller_access import effective_menu_role
    from app.services.users import parse_force_join_channels, parse_force_join_entries

    ui = await get_all_settings(session)
    raw_fj = ui.get("force_join_channel")
    force_entries = parse_force_join_entries(raw_fj)
    channels = parse_force_join_channels(raw_fj)
    enabled = ui.get("force_join_enabled")
    role_for_force = await effective_menu_role(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if not on(enabled) or not channels or role_for_force != "user":
        await callback.answer("ادامه دهید ✅")
        await state.clear()
        if callback.message:
            await render_home(
                callback.message,
                session,
                db_user,
                seed_reply_kb=True,
                is_reseller_bot=is_reseller_bot,
                reseller_owner_id=reseller_owner_id,
                ui=ui,
                effective_role=role_for_force,
            )
        return

    clear_force_join_member_cache(int(db_user.telegram_id))
    missing, unverified = await check_force_join_all(
        callback.bot, int(db_user.telegram_id), channels, entries=force_entries
    )
    if missing or unverified:
        text, fj_kw = force_join_block_outbound(
            missing, unverified, custom=ui.get("force_join_msg")
        )
        markup = kb.force_join_inline_keyboard(
            raw_fj, ui=ui, channels=channels
        )
        alert = (
            feedback.JOIN_NOT_CONFIRMED
            if unverified and not missing
            else "هنوز عضو کانال‌ها نشده‌اید — چند ثانیه بعد دوباره بزنید"
        )
        await callback.answer(alert, show_alert=True)
        if callback.message:
            try:
                await callback.message.edit_text(text, reply_markup=markup, **fj_kw)
            except Exception:
                try:
                    await callback.message.answer(text, reply_markup=markup, **fj_kw)
                except Exception:
                    logger.debug("cb_force_join_check: ignored failure", exc_info=True)
        return

    await callback.answer("عضویت تأیید شد ✅")
    await state.clear()
    from app.services.terms import needs_entry_gate
    from app.bot.handlers.terms import show_terms_prompt

    entry_prompt = await needs_entry_gate(
        session,
        db_user,
        ui,
        menu_role=role_for_force,
        reseller_owner_id=reseller_owner_id,
    )
    if entry_prompt is not None:
        if callback.message:
            await show_terms_prompt(callback.message, entry_prompt, ui)
        return
    if callback.message:
        await render_home(
            callback.message,
            session,
            db_user,
            seed_reply_kb=True,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
            ui=ui,
            effective_role=role_for_force,
        )

@router.callback_query(F.data == "menu:home")
async def cb_home(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    await callback.answer()
    await state.clear()
    if callback.message:
        await render_home(
            callback.message,
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )

@router.callback_query(F.data == "menu:as_user")
async def cb_home_as_user(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    """Admin preview of the customer menu (reply keyboard)."""
    from app.bot.menu_nav import build_main_reply_keyboard
    from app.services.formatting import format_message

    await callback.answer()
    ui = await get_all_settings(session)
    text = format_message(
        "👁 پیش‌نمایش منوی کاربر",
        "منوی زیر همان منویی است که مشتری می‌بیند.",
    )
    if callback.message:
        try:
            await callback.message.edit_text(text)
        except Exception:
            logger.debug("cb_home_as_user: ignored failure", exc_info=True)
        markup, _, _ = await build_main_reply_keyboard(
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
            as_user=True,
            ui=ui,
        )
        await callback.message.answer(text, reply_markup=markup)

@router.message(Command("menu"))
async def cmd_menu(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    await state.clear()
    note_throwaway(message)
    await render_home(
        message,
        session,
        db_user,
        seed_reply_kb=True,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )

@router.message(Command("help"))
async def cmd_help(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    """Telegram /help — guide_text from settings (no longer a keyboard button)."""
    from app.bot.menu_nav import build_main_reply_keyboard
    from app.services.rich_text import outbound_setting_text, rich_plain_text

    ui = await get_all_settings(session)
    raw = ui.get("guide_text")
    if not rich_plain_text(raw).strip():
        raw = (
            feedback.GUIDE_TEXT_NOT_SET
        )
    text, send_kw = outbound_setting_text(raw, title="📘 راهنما")
    main_kb, _, _ = await build_main_reply_keyboard(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    await message.answer(text, reply_markup=main_kb, **send_kw)

@router.message(F.text.func(kb.is_cancel_text))
async def orphan_cancel(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    """انصراف outside FSM restores main KB; inside FSM let state handlers run first."""
    from aiogram.dispatcher.event.bases import SkipHandler

    cur = await state.get_state()
    if cur:
        raise SkipHandler()
    from app.bot.menu_nav import restore_main_reply

    await restore_main_reply(
        message,
        session,
        db_user,
        text="🏠 منوی اصلی",
        state=state,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )

@router.callback_query(F.data == "help:guide")
async def help_guide(callback: CallbackQuery, session: AsyncSession):
    from app.services.rich_text import outbound_setting_text, rich_plain_text

    await callback.answer()
    ui = await get_all_settings(session)
    raw = ui.get("guide_text")
    if not rich_plain_text(raw).strip():
        raw = (
            feedback.GUIDE_TEXT_NOT_SET
        )
    text, send_kw = outbound_setting_text(raw, title="📘 راهنما")
    if callback.message:
        await safe_edit_text(
            callback.message,
            text,
            reply_markup=kb.back_home(ui),
            **send_kw,
        )

async def _link_subscription(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    token: str,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    from app.bot.service_import_ui import announce_new_request, import_enabled
    from app.services.formatting import format_message
    from app.services.service_import import (
        PENDING_NOTICE,
        ImportOutcome,
        ServiceImportError,
        import_existing_service,
    )

    await delete_user_message(message)  # the link is a bearer secret, keep it out of the chat
    ui = await get_all_settings(session)
    # Same checks as the in-bot flow: the service must belong to this shop's panel admin and to
    # nobody else. Without «افزودن سرویس قبلی» the attachment stays view-only, as before.
    shop_id = int(reseller_owner_id) if is_reseller_bot and reseller_owner_id else None
    try:
        result = await import_existing_service(
            session, user=db_user, raw_link=token, shop_id=shop_id, renewable=import_enabled(ui)
        )
    except ServiceImportError as exc:
        await message.answer(str(exc))
        await render_home(
            message,
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    if result.outcome == ImportOutcome.PENDING_APPROVAL:
        await message.answer(format_message("⏳ در انتظار تأیید", PENDING_NOTICE))
        await announce_new_request(message, session, db_user, result)
        return
    from app.bot.nav_inline import service_card_keyboard

    await message.answer(
        format_message("✅ اتصال سرویس", service_card(result.info)),
        reply_markup=service_card_keyboard(int(result.service.id), ui),
    )
