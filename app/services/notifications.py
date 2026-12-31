from __future__ import annotations

"""Admin Telegram notification preferences and dispatch."""

import asyncio
import html
import logging
from contextlib import nullcontext
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, InputRichMessage, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import BotUser, Order, OrderStatus, Payment, ResellerApplication, ServiceEmergency, UserService
from app.services.numbers import normalize_digits, to_fa_digits
from app.services.delivery_recovery_policy import staff_follow_up_note
from app.services.message_variables import DOMAIN_QR
from app.services.notice_cleanup import remember_for_cleanup, with_delete_button, withholding_delete_button
from app.services.notice_links import notice_markup
from app.services.notify_bot import ROUTABLE_KEYS, NoticeButtons, deliver_platform_notice
from app.services.payment_method_labels import payment_method_fa
from app.services.plan_change_notes import renewal_label
from app.services.order_target_service import is_renewal_order, order_service_labels, renewal_service_label
from app.services.formatting import (
    format_number,
    format_bytes,
    format_bytes_ratio,
    format_expire,
    format_message,
    format_toman,
    format_uptime,
    kv_line,
)
from app.services.receipt_texts import is_text_receipt
from app.services.replaceable_notices import emergency_replace_key, replace_notices
from app.services.rich_text import visible_text
from app.services.staff_notice_card import (
    NoticeCard,
    NoticeRow,
    rich_unless_refused as _rich_unless_refused,
    customer_rows,
    rows_html,
    send_notice_card,
)
from app.services.support_button import support_markup
from app.services.ticket_answer_message import StaffAnswer, send_staff_answer
from app.services.ticket_buttons import answer_button, close_button, two_columns
from app.services.ticket_live_screens import CUSTOMER as CUSTOMER_SCREEN
from app.services.ticket_live_screens import refresh_screens, resend_screen
from app.services.ticket_notices import customer_notice_key, retire_answered_notices, ticket_notice_key
from app.services.users import get_all_settings, on, set_settings_bulk
from app.services.chat_records import keeps_sent

logger = logging.getLogger(__name__)

VIEW_AND_ANSWER = "👁 نمایش و پاسخ"


def ticket_action_markup(
    ticket_id: int,
    *,
    user_id: int | None = None,
    shop_id: int | None = None,
    for_customer: bool = False,
) -> InlineKeyboardMarkup:
    """«نمایش و پاسخ» / «بستن» under a ticket notice; staff also get the customer card and a note button."""
    tid = int(ticket_id)
    rows = [[answer_button(VIEW_AND_ANSWER, f"tkt:reply:{tid}"), close_button("🗃 بستن", f"tkt:close:{tid}")]]
    if for_customer:
        return InlineKeyboardMarkup(inline_keyboard=rows)
    customer = customer_markup(user_id=user_id, service_id=None, shop_id=shop_id)
    extra = [button for row in (customer.inline_keyboard if customer else []) for button in row]
    extra.append(InlineKeyboardButton(text="📝 یادداشت داخلی", callback_data=f"tkt:note:{tid}"))
    rows.extend(two_columns(extra))
    return InlineKeyboardMarkup(inline_keyboard=rows)


# (setting_key, title, description, default "1"|"0")
NOTIFY_PREFS: list[tuple[str, str, str, str]] = [
    (
        "notify_panel_update",
        "نسخه جدید پنل",
        "وقتی نسخهٔ تازه آماده شود.",
        "1",
    ),
    (
        "notify_ssl_expiry",
        "انقضای گواهی SSL پنل",
        "اگر گواهی دامنه کمتر از ۱۴ روز مهلت داشته باشد.",
        "1",
    ),
    (
        "notify_panel_capacity",
        "نزدیک پر شدن ظرفیت",
        "وقتی سقف حجم یا کاربر فروشگاه نزدیک شود.",
        "1",
    ),
    (
        "notify_panel_delivery_failures",
        "تحویل ناموفق در انتظار",
        "وقتی تحویل‌های ناموفق بیشتر شود.",
        "1",
    ),
    (
        "notify_service_panel_missing",
        "سرویس حذف‌شده از پنل",
        "وقتی سرویس مشتری زودتر از موعد از پاسارگارد حذف شود.",
        "1",
    ),
    (
        "notify_service_cancellation",
        "درخواست لغو سرویس",
        "با دلیل مشتری و لینک بررسی.",
        "1",
    ),
    (
        "notify_outage_report",
        "گزارش قطعی مشتریان",
        "وقتی گزارش‌های یک کانفیگ به آستانهٔ هشدار برسد.",
        "1",
    ),
    (
        "notify_service_emergency",
        "درخواست سرویس اضطراری",
        "وقتی تأیید شما لازم باشد.",
        "1",
    ),
    (
        "notify_service_import_request",
        "درخواست افزودن سرویس قبلی",
        "وقتی تأیید شما لازم باشد.",
        "1",
    ),
    (
        "notify_entry_approval",
        "درخواست ورود کاربر جدید",
        "با دکمه‌های تأیید، رد و مسدود.",
        "1",
    ),
    (
        "notify_new_subscription",
        "اشتراک جدید / تمدید",
        "وقتی خرید یا تمدید تحویل شود.",
        "1",
    ),
    (
        "notify_new_member",
        "عضو جدید ربات",
        "وقتی کاربر تازه‌ای ربات را استارت کند.",
        "0",
    ),
    (
        "notify_trial_claimed",
        "دریافت اکانت تست",
        "وقتی کاربری تست رایگان بگیرد.",
        "1",
    ),
    (
        "notify_pending_approval",
        "نیاز به تأیید",
        "رسیدی که منتظر شماست، با دکمهٔ تأیید و رد.",
        "1",
    ),
    (
        "notify_new_order",
        "سفارش جدید",
        "وقتی کاربر برای سفارش رسید بفرستد.",
        "0",
    ),
    (
        "notify_wallet_topup",
        "شارژ کیف پول",
        "بعد از هر شارژ موفق.",
        "1",
    ),
    (
        "notify_new_ticket",
        "تیکت پشتیبانی",
        "پیام تازهٔ مشتری، با دکمهٔ پاسخ.",
        "1",
    ),
    (
        "notify_auto_approve",
        "تأیید یا رد خودکار",
        "وقتی رسیدی خودکار تأیید یا رد شود.",
        "1",
    ),
    (
        "notify_account_edits",
        "ویرایش حساب کاربران",
        "مسدودی، تغییر نقش و حذف کاربر.",
        "1",
    ),
]

# Platform-owner only — never exposed or stored for reseller / sub-admin shops.
PLATFORM_ONLY_NOTIFY_KEYS: frozenset[str] = frozenset(
    {
        "notify_account_edits",
        "notify_wallet_topup",
        "notify_panel_update",
        "notify_ssl_expiry",
    }
)

# Keys that only make sense for a reseller shop (nothing to announce for the platform itself).
SHOP_ONLY_NOTIFY_KEYS: frozenset[str] = frozenset({"notify_panel_capacity"})

# Alerts about the panel itself rather than a sale; the settings tab marks them «سیستم».
SYSTEM_NOTIFY_KEYS: frozenset[str] = frozenset(
    {"notify_panel_update", "notify_ssl_expiry", "notify_panel_delivery_failures", "notify_service_panel_missing"}
)

# What the platform Owner sees and toggles.
PLATFORM_NOTIFY_PREFS: list[tuple[str, str, str, str]] = [
    item for item in NOTIFY_PREFS if item[0] not in SHOP_ONLY_NOTIFY_KEYS
]

# Shop notify key → at least one of these feature perms is required to see/toggle it.
SHOP_NOTIFY_PERM_MAP: dict[str, frozenset[str]] = {
    "notify_service_cancellation": frozenset({"orders"}),
    "notify_service_emergency": frozenset({"emergency_service"}),
    "notify_outage_report": frozenset({"outage_reports"}),
    "notify_panel_capacity": frozenset({"dashboard"}),
    "notify_panel_delivery_failures": frozenset({"orders"}),
    "notify_service_panel_missing": frozenset({"orders"}),
    "notify_service_import_request": frozenset({"service_import"}),
    "notify_entry_approval": frozenset({"customers_approve"}),
    "notify_new_subscription": frozenset({"orders", "payments"}),
    "notify_pending_approval": frozenset({"payments"}),
    "notify_new_order": frozenset({"orders"}),
    "notify_trial_claimed": frozenset({"orders"}),
    "notify_new_member": frozenset({"dashboard", "customer_notes"}),
    "notify_new_ticket": frozenset({"tickets"}),
    "notify_auto_approve": frozenset({"payments"}),
}

_SHOP_NOTIFY_DEFAULTS: dict[str, str] = {
    key: default
    for key, _, _, default in NOTIFY_PREFS
    if key not in PLATFORM_ONLY_NOTIFY_KEYS and key in SHOP_NOTIFY_PERM_MAP
}


def shop_notify_catalog(perms: list[str] | set[str] | None) -> list[tuple[str, str, str, str]]:
    """NOTIFY_PREFS subset a shop staff member may customize, based on feature ACL."""
    from app.services.resellers import with_shop_settings

    perm_set = set(with_shop_settings(list(perms or [])))
    out: list[tuple[str, str, str, str]] = []
    for key, title, help_text, default in NOTIFY_PREFS:
        if key in PLATFORM_ONLY_NOTIFY_KEYS:
            continue
        needed = SHOP_NOTIFY_PERM_MAP.get(key)
        if not needed:
            continue
        if needed & perm_set:
            out.append((key, title, help_text, default))
    return out


def shop_notify_allowed_keys(perms: list[str] | set[str] | None) -> set[str]:
    return {key for key, *_ in shop_notify_catalog(perms)}


async def get_notify_prefs(session: AsyncSession) -> dict[str, bool]:
    """Platform-owner prefs from global Setting (never ResellerSetting)."""
    # reseller_id=0 forces platform scope even if a shop ContextVar is active
    ui = await get_all_settings(session, reseller_id=0)
    return {key: on(ui.get(key, default)) for key, _, _, default in NOTIFY_PREFS}


async def get_shop_notify_prefs(session: AsyncSession, reseller_id: int) -> dict[str, bool]:
    """Shop prefs from ResellerSetting only — never inherit owner/global notify_*."""
    from app.db.models import ResellerSetting

    rid = int(reseller_id)
    keys = list(_SHOP_NOTIFY_DEFAULTS.keys())
    result = await session.execute(
        select(ResellerSetting).where(
            ResellerSetting.reseller_user_id == rid,
            ResellerSetting.key.in_(keys),
        )
    )
    rows = {r.key: r.value for r in result.scalars().all()}
    return {key: on(rows.get(key, _SHOP_NOTIFY_DEFAULTS[key])) for key in keys}


async def save_notify_prefs(session: AsyncSession, form: dict[str, Any]) -> None:
    """Save platform-owner prefs to global Setting only."""
    payload = {
        key: ("1" if form.get(f"s_{key}") in {"1", "on", "true", True} else "0")
        for key, _, _, _ in NOTIFY_PREFS
    }
    # reseller_id=0 forces platform Setting even inside a shop request context
    await set_settings_bulk(session, payload, reseller_id=0)


async def save_shop_notify_prefs(
    session: AsyncSession,
    reseller_id: int,
    form: dict[str, Any],
    *,
    allowed_keys: set[str],
) -> None:
    """Save shop prefs to ResellerSetting. Rejects platform-only / out-of-ACL keys."""
    rid = int(reseller_id)
    safe = {
        key
        for key in allowed_keys
        if key in _SHOP_NOTIFY_DEFAULTS and key not in PLATFORM_ONLY_NOTIFY_KEYS
    }
    payload = {
        key: ("1" if form.get(f"s_{key}") in {"1", "on", "true", True} else "0")
        for key in safe
    }
    if not payload:
        return
    await set_settings_bulk(session, payload, reseller_id=rid)


async def notify_enabled(
    session: AsyncSession,
    key: str,
    *,
    reseller_id: int | None = None,
) -> bool:
    if reseller_id is not None:
        if key in PLATFORM_ONLY_NOTIFY_KEYS or key not in _SHOP_NOTIFY_DEFAULTS:
            return False
        prefs = await get_shop_notify_prefs(session, int(reseller_id))
        return bool(prefs.get(key, False))
    prefs = await get_notify_prefs(session)
    return bool(prefs.get(key, False))


async def _send_card(bot: Bot, chat_id: int, card: NoticeCard, markup: InlineKeyboardMarkup | None) -> Message:
    """One chat gets ``card`` as a rich message, or as its HTML text where Telegram refuses rich."""
    return await send_notice_card(bot, chat_id, card, markup=markup)


async def _send_single_chat_with_retry(
    bot: Bot,
    admin_id: int,
    text: str,
    *,
    markup: InlineKeyboardMarkup | None,
    photo: str | None,
    rich: InputRichMessage | None,
) -> Message:
    """Send one admin notice, retrying once when Telegram returns a short RetryAfter."""

    async def _attempt() -> Message:
        message = await _rich_unless_refused(bot, admin_id, rich, markup) if rich is not None else None
        if message is None and photo:
            return await bot.send_photo(
                admin_id,
                photo=photo,
                caption=text[:1024],
                reply_markup=markup,
                parse_mode="HTML",
            )
        if message is None:
            return await bot.send_message(
                admin_id, text, reply_markup=markup, parse_mode="HTML"
            )
        return message

    try:
        return await _attempt()
    except TelegramRetryAfter as retry_exc:
        delay = float(getattr(retry_exc, "retry_after", 0) or 0)
        if 0 < delay <= 5.0:
            await asyncio.sleep(delay)
            return await _attempt()
        raise


@keeps_sent
async def _send_to_chats(
    bot: Bot,
    chat_ids: list[int],
    text: str,
    *,
    markup: InlineKeyboardMarkup | None = None,
    photo: str | None = None,
    sent_messages: list[Message] | None = None,
    rich: InputRichMessage | None = None,
) -> int:
    """Send ``text`` to each chat once; with ``rich`` the rich message first and ``text`` only where it is refused."""
    import asyncio
    import logging

    log = logging.getLogger(__name__)
    targets: list[int] = []
    seen: set[int] = set()
    for raw in chat_ids:
        try:
            aid = int(raw)
        except (TypeError, ValueError):
            continue
        if aid <= 0 or aid in seen:
            continue
        seen.add(aid)
        targets.append(aid)

    if not targets:
        return 0
    # Screen buttons open a panel under the notice, so the notice itself is never overwritten.
    markup = notice_markup(markup)

    ok = 0
    lock = asyncio.Lock()

    async def _one(admin_id: int) -> None:
        nonlocal ok
        try:
            message = await _send_single_chat_with_retry(
                bot, admin_id, text, markup=markup, photo=photo, rich=rich
            )
            async with lock:
                ok += 1
                if sent_messages is not None:
                    sent_messages.append(message)
        except Exception:
            log.warning("notify send failed chat_id=%s", admin_id, exc_info=True)
            if photo:
                try:
                    message = await bot.send_message(
                        admin_id, text, reply_markup=markup, parse_mode="HTML"
                    )
                    async with lock:
                        ok += 1
                        if sent_messages is not None:
                            sent_messages.append(message)
                except Exception:
                    logger.warning("_one: text fallback failed chat_id=%s", admin_id, exc_info=True)

    await asyncio.gather(
        *(_one(admin_id) for admin_id in targets),
        return_exceptions=True,
    )
    return ok


async def _send_admins(
    bot: Bot,
    text: str,
    *,
    markup: InlineKeyboardMarkup | None = None,
    photo: str | None = None,
    extra_chat_ids: list[int] | None = None,
    rich: InputRichMessage | None = None,
) -> None:
    """Legacy helper: platform ADMIN_IDS + optional extras (same gate already applied)."""
    await _send_to_chats(
        bot,
        list(get_settings().admin_ids) + list(extra_chat_ids or []),
        text,
        markup=markup,
        photo=photo,
        rich=rich,
    )


# Distinguishes "caller omitted ticket scope" from "explicit platform ticket (None)".
_TICKET_RID_UNSET = object()


async def _resolve_shop_reseller_id(
    session: AsyncSession,
    *,
    order: Order | None = None,
    payment: Payment | None = None,
    ticket_user_id: int | None = None,
    ticket_reseller_id: object = _TICKET_RID_UNSET,
) -> int | None:
    if order is not None and order.reseller_id:
        return int(order.reseller_id)
    if payment is not None:
        if payment.is_wallet_topup:
            # A top-up belongs to the wallet's shop (None = the platform's wallet).
            return int(payment.wallet_shop_id) if payment.wallet_shop_id else None
        if payment.order_id:
            ord_row = await session.get(Order, payment.order_id)
            if ord_row and ord_row.reseller_id:
                return int(ord_row.reseller_id)
    # Explicit Ticket.reseller_id (including None = platform) is authoritative
    if ticket_reseller_id is not _TICKET_RID_UNSET:
        return int(ticket_reseller_id) if ticket_reseller_id is not None else None
    # Legacy fallback only when ticket scope was not passed
    if ticket_user_id is not None:
        user = await session.get(BotUser, int(ticket_user_id))
        if user and user.reseller_id:
            return int(user.reseller_id)
    return None


async def _shop_recipient_chat_ids(
    session: AsyncSession,
    reseller_id: int,
    notify_key: str,
) -> list[int]:
    """Owner + bot_admin_ids for a shop, if profile may receive this notify key.

    Ticket notifies always target the shop owner (+ bot admins) — feature ACL must
    not silently drop delivery (empty web_permissions previously blocked all DMs).
    """
    import logging

    from app.db.models import ResellerProfile
    from app.services.reseller_access import parse_telegram_ids
    from app.services.resellers import has_bot_perm

    log = logging.getLogger(__name__)
    if notify_key in PLATFORM_ONLY_NOTIFY_KEYS:
        return []
    needed = SHOP_NOTIFY_PERM_MAP.get(notify_key)
    if not needed:
        return []

    profile = (
        await session.execute(
            select(ResellerProfile).where(ResellerProfile.user_id == int(reseller_id))
        )
    ).scalar_one_or_none()
    if profile is None or not profile.is_active:
        log.warning("shop notify: no active profile rid=%s key=%s", reseller_id, notify_key)
        return []
    # Ticket DMs are mandatory for the shop owner; other keys still respect ACL
    if notify_key != "notify_new_ticket":
        if not any(has_bot_perm(profile, p) for p in needed):
            log.warning(
                "shop notify: ACL denied rid=%s key=%s needed=%s",
                reseller_id,
                notify_key,
                sorted(needed),
            )
            return []

    from app.services.platform_identity import (
        deliverable_telegram_id,
        is_synthetic_telegram_id,
    )

    ids: list[int] = []
    seen: set[int] = set()
    owner = await session.get(BotUser, int(reseller_id))
    if owner and owner.telegram_id is not None:
        raw_tid = int(owner.telegram_id)
        tid = deliverable_telegram_id(raw_tid)
        if tid is not None:
            seen.add(tid)
            ids.append(tid)
        elif is_synthetic_telegram_id(raw_tid):
            log.warning(
                "shop notify: owner telegram_id is synthetic/invalid rid=%s tid=%s",
                reseller_id,
                raw_tid,
            )
    for raw in parse_telegram_ids(profile.bot_admin_ids):
        tid = deliverable_telegram_id(raw)
        if tid is not None and tid not in seen:
            seen.add(tid)
            ids.append(tid)
    if not ids:
        log.warning(
            "shop notify: no deliverable chat ids rid=%s key=%s",
            reseller_id,
            notify_key,
        )
    return ids


def _send_kwargs(
    markup: InlineKeyboardMarkup | None, photo: str | None, rich: InputRichMessage | None
) -> dict[str, Any]:
    """Keyword arguments for ``_send_to_chats``; ``rich`` only when there is one."""
    kwargs: dict[str, Any] = {"markup": markup, "photo": photo}
    if rich is not None:
        kwargs["rich"] = rich
    return kwargs


def _removable_markup(markup: InlineKeyboardMarkup | None, removable: bool) -> InlineKeyboardMarkup | None:
    """``markup`` with the red delete row when the notice may be deleted by hand."""
    return with_delete_button(markup) if removable else markup


# Financial and operational notices stay in the admin chat until the admin deletes them manually.
_PERSISTENT_ADMIN_NOTICE_KEYS = frozenset(
    {
        "notify_new_subscription",
        "notify_wallet_topup",
        "notify_auto_approve",
        "notify_panel_delivery_failures",
        "notify_service_cancellation",
        "notify_service_panel_missing",
    }
)


def _clear_on_next_interaction(bot: Bot, key: str, sent: list[Message], removable: bool) -> None:
    """Low-priority informational notices go with the chat's next interaction; financial alerts stay."""
    if removable and key in ROUTABLE_KEYS and key not in _PERSISTENT_ADMIN_NOTICE_KEYS:
        remember_for_cleanup(bot, sent)


async def _skip_live_screens(
    bot: Bot, session: AsyncSession, ticket_id: int | None, targets: list[int]
) -> tuple[list[int], int]:
    """Redraw open screens of ``ticket_id``; returns the chats still to notify and how many were redrawn."""
    if ticket_id is None:
        return targets, 0
    live = await refresh_screens(bot, session, ticket_id, targets)
    return [t for t in targets if int(t) not in live], len(live)


async def _dispatch_dual_notify(
    bot: Bot,
    session: AsyncSession,
    key: str,
    text: str,
    *,
    markup: InlineKeyboardMarkup | None = None,
    photo: str | None = None,
    order: Order | None = None,
    payment: Payment | None = None,
    ticket_user_id: int | None = None,
    ticket_reseller_id: object = _TICKET_RID_UNSET,
    platform: bool = True,
    shop: bool = True,
    replace_key: str | None = None,
    rich: InputRichMessage | None = None,
    live_ticket_id: int | None = None,
) -> int:
    """Route staff notifications with hard shop isolation.

    With ``live_ticket_id`` a chat that has that ticket's conversation screen open gets the screen
    redrawn instead of the notice (``ticket_live_screens``).

    With ``rich`` each chat gets that rich message, and ``text`` only where Telegram refuses it.

    With ``replace_key`` the message replaces the previous one of that key in each chat
    (``replaceable_notices``) instead of piling up.

    Returns the number of successful Telegram deliveries (0 = nobody got it).

    If the event belongs to a reseller shop, ONLY that shop's staff are notified
    (via the shop bot) — platform ADMIN_IDS never receive shop-scoped events.
    Platform customers (no reseller_id) notify ADMIN_IDS only.
    """
    import logging

    log = logging.getLogger(__name__)
    rid: int | None = None

    buttons = NoticeButtons(session, bot, markup, text=text, recipients=list(get_settings().admin_ids))

    async def _send(send_bot: Bot, targets: list[int], link_only: bool = False) -> int:
        # Sending to no chat is a no-op, so chats that all show the screen need no branch here.
        targets, live = await _skip_live_screens(send_bot, session, live_ticket_id, targets)
        sent_messages: list[Message] = []
        # The notification bot handles no taps: links, and a link that reopens the notice in the main bot.
        # A payment under review is acted on, and its message is edited when another admin decides.
        removable = payment is None and not link_only
        routed_markup = _removable_markup(await buttons.for_send(link_only), removable)
        kwargs = _send_kwargs(routed_markup, photo, rich)
        kwargs["sent_messages"] = sent_messages
        with nullcontext() if removable else withholding_delete_button():
            count = live + await _send_to_chats(send_bot, targets, text, **kwargs)
        _clear_on_next_interaction(send_bot, key, sent_messages, removable)
        if replace_key:
            await replace_notices(session, send_bot, replace_key, sent_messages)
            return count
        if sent_messages and key == "notify_pending_approval" and payment is not None:
            from app.services.payment_review_messages import (
                remember_review_message, sync_review_messages,
            )

            for message in sent_messages:
                await remember_review_message(session, payment.id, send_bot, message, rich=rich, text=text)
            await session.commit()
            # Another admin may have acted while fan-out was still sending.
            await sync_review_messages(session, payment.id, bot=send_bot)
        return count

    if shop and key not in PLATFORM_ONLY_NOTIFY_KEYS:
        rid = await _resolve_shop_reseller_id(
            session,
            order=order,
            payment=payment,
            ticket_user_id=ticket_user_id,
            ticket_reseller_id=ticket_reseller_id,
        )

    # --- Shop-scoped: never fan-out to platform owner ---
    if rid is not None:
        # Ticket DMs always attempt delivery; other keys respect shop notify prefs
        if key != "notify_new_ticket" and not await notify_enabled(session, key, reseller_id=rid):
            log.warning("shop notify disabled key=%s rid=%s", key, rid)
            return 0
        targets = await _shop_recipient_chat_ids(session, rid, key)
        if not targets:
            return 0
        from app.services.reseller_bots import open_notify_bot_for_reseller
        from app.services.resellers import get_reseller_profile
        from app.services.secret_box import reveal_bot_token

        shop_bot = None
        should_close = False
        # Prefer the live bot that received the user update when it is this shop
        profile = await get_reseller_profile(session, int(rid))
        live_token = (getattr(bot, "token", None) or "").strip()
        shop_token = ((reveal_bot_token(profile.bot_token) if profile else None) or "").strip()
        if live_token and shop_token and live_token == shop_token:
            shop_bot, should_close = bot, False
        else:
            shop_bot, should_close = await open_notify_bot_for_reseller(session, rid)
        if shop_bot is None:
            log.warning("shop notify: no bot for rid=%s key=%s", rid, key)
            return 0
        try:
            return await _send(shop_bot, targets)
        finally:
            if should_close:
                try:
                    await shop_bot.session.close()
                except Exception:
                    logger.debug("_dispatch_dual_notify: ignored failure", exc_info=True)

    # --- Platform-only customers / wallet / account edits ---
    if platform and await notify_enabled(session, key):
        return await deliver_platform_notice(session, key, bot, list(get_settings().admin_ids), _send)
    return 0


def _approval_markup(
    *,
    order_id: int | None = None,
    payment_id: int | None = None,
    ui: dict | None = None,
) -> InlineKeyboardMarkup:
    """Review buttons. Prefer payrev (shop + platform can use); ordrev is platform-only."""
    from app.services.button_styles import style_kwargs

    if payment_id is not None:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="✅ تأیید",
                        callback_data=f"payrev:ok:{payment_id}",
                        **style_kwargs(ui, "confirm", fallback="success"),
                    ),
                    InlineKeyboardButton(
                        text="❌ رد",
                        callback_data=f"payrev:no:{payment_id}",
                        **style_kwargs(ui, "reject", fallback="danger"),
                    ),
                ]
            ]
        )
    assert order_id is not None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ تأیید",
                    callback_data=f"ordrev:ok:{order_id}",
                    **style_kwargs(ui, "confirm", fallback="success"),
                ),
                InlineKeyboardButton(
                    text="❌ رد",
                    callback_data=f"ordrev:no:{order_id}",
                    **style_kwargs(ui, "reject", fallback="danger"),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📋 جزئیات سفارش",
                    callback_data=f"adm:order:{order_id}",
                )
            ],
        ]
    )


def _merge_markups(*parts: InlineKeyboardMarkup | None) -> InlineKeyboardMarkup | None:
    """Stack non-empty keyboard rows; return None when nothing remains."""
    rows: list[list[InlineKeyboardButton]] = []
    for part in parts:
        if part is not None:
            rows.extend(part.inline_keyboard)
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def _payment_customer_shop_id(
    payment: Payment, order: Order | None
) -> int | None:
    """Shop scope for customer-card buttons under a payment notice."""
    if payment.is_wallet_topup:
        return payment.wallet_shop_id
    return order.reseller_id if order is not None else None


def _joined(*parts: str) -> str:
    """Several short values on one report row, skipping the empty ones."""
    return " · ".join(part for part in parts if part)


def _reference_row(*, payment_id: int | None = None, order_id: int | None = None) -> NoticeRow:
    """Payment and order numbers share one row; the order alone when there is no payment."""
    if payment_id is None:
        return NoticeRow("🧾", "سفارش", f"#{order_id}")
    return NoticeRow("🧾", "پرداخت", _joined(f"#{payment_id}", f"سفارش #{order_id}" if order_id else ""))


def _amount_row(amount: int, method: str | None, *, icon: str = "💰") -> NoticeRow:
    """The amount with how it was paid, so the method needs no row of its own."""
    shown = format_toman(amount, get_settings().currency)
    return NoticeRow(icon, "مبلغ", _joined(shown, payment_method_fa(method) if method else ""))


_buyer_rows = customer_rows


def _buyer_lines(user: BotUser | None, telegram_id: int | None = None) -> list[str]:
    """``_buyer_rows`` as Telegram HTML lines."""
    return rows_html(_buyer_rows(user, telegram_id))


async def notify_new_subscription(
    bot: Bot,
    session: AsyncSession,
    *,
    order: Order,
    user_tg_id: int | None,
    user_name: str | None = None,
    plan_name: str | None = None,
    needs_approval: bool = False,
    after_retry: bool = False,
) -> None:
    """Inform platform admins and/or shop staff that a subscription was delivered.

    A renewal keeps its target ``service_id`` before it is applied, so the order status is
    the only proof of delivery: an undelivered order never gets a «تحویل‌شده» notice (its
    staff already got the stuck-delivery notice instead).
    """
    if not needs_approval and order.status != OrderStatus.DELIVERED.value:
        logger.warning("delivered notice skipped: order=%s status=%s", order.id, order.status)
        return
    user = await session.get(BotUser, order.user_id) if order.user_id else None
    _ = user_name  # kept for callers; the report is built from the user row
    # An add-on's kind is already the title, so it gets no «نوع» row here.
    rows, addon_details = await _order_rows(
        session, order, user, user_tg_id, plan_name=plan_name, show_kind=False
    )
    rows.append(NoticeRow("📌", "وضعیت", "نیاز به تأیید" if needs_approval else "تحویل‌شده"))
    if after_retry:
        rows.append(NoticeRow("🔁", "پیگیری", "بعد از قطعی موقت پنل، با تلاش خودکار انجام شد"))
    note = (order.note or "").strip()
    if addon_details:
        title = f"➕ {addon_details}"
    elif note.startswith("renew:"):
        title = f"🔄 {renewal_label(note, renewal='تمدید اشتراک')}"
    else:
        title = "🆕 اشتراک جدید"
    card = NoticeCard(title, rows)
    if needs_approval:
        markup = _approval_markup(order_id=order.id)
    else:
        # Delivered notices open the customer card (and the service card on the platform bot).
        note_raw = (order.note or "").strip()
        is_agency_fee = note_raw.startswith("reseller_app:")
        markup = customer_markup(
            user_id=order.user_id,
            service_id=None if is_agency_fee else order.service_id,
            shop_id=order.reseller_id,
        )
    await _dispatch_dual_notify(
        bot,
        session,
        "notify_new_subscription",
        card.text(),
        markup=markup,
        order=order,
        rich=card.rich(),
    )


async def _order_rows(
    session: AsyncSession,
    order: Order,
    user: BotUser | None,
    user_tg_id: int | None,
    *,
    plan_name: str | None,
    show_kind: bool = True,
) -> tuple[list[NoticeRow], str | None]:
    """The order, its amount and buyer and what was bought; also the add-on kind when it is one."""
    rows = [
        _reference_row(order_id=order.id),
        _amount_row(order.amount, order.payment_method),
        *_buyer_rows(user, user_tg_id),
    ]
    addon_details = await _addon_order_detail_rows(session, order)
    if addon_details:
        kind, details = addon_details
        kind_rows = [NoticeRow("📦", "نوع", kind)] if show_kind else []
        return [*rows, *kind_rows, *details], kind
    if plan_name:
        rows.append(NoticeRow("💎", "پلن", plan_name, verbatim=True))
    return [*rows, *await _renewal_service_rows(session, order)], None


def _service_row(label: str) -> NoticeRow:
    """«سرویس» row; a real username keeps its own left-to-right run, a bare ``#id`` does not."""
    return NoticeRow("🔗", "سرویس", label, ltr=not label.startswith("#"))


async def _renewal_service_rows(session: AsyncSession, order: Order) -> list[NoticeRow]:
    """Which of the customer's services a renewal extends, so several services are not confused."""
    label = await renewal_service_label(session, order)
    return [_service_row(label)] if label else []


PENDING_REVIEW_TITLE = "⏳ نیاز به تأیید"
PENDING_REVIEW_HINT = "از دکمه‌های زیر تأیید یا رد کنید."


def _crypto_quote_rows(payment: Payment) -> list[NoticeRow]:
    """The wallet, its full copyable address and the crypto amount asked for, to check the receipt against."""
    from app.services.crypto_rates import quote_lines, wallet_line

    wallet = wallet_line(payment)
    rows = [NoticeRow("👛", "ولت", wallet, ltr=True)] if wallet else []
    address = str(getattr(payment, "crypto_address", None) or "").strip()
    if address:
        rows.append(NoticeRow("📍", "آدرس ولت", address, code=True, ltr=True))
    quote = quote_lines(payment)
    if quote is None:
        return rows
    amount, rate, validity = quote
    rows += [NoticeRow("💎", "مبلغ مورد انتظار", amount, ltr=True), NoticeRow("📈", "نرخ (تومان)", rate)]
    if validity:
        rows.append(NoticeRow("⏳", "اعتبار نرخ", validity))
    return rows


def _payment_head_rows(
    payment: Payment, order: Order | None, user: BotUser | None, telegram_id: int | None = None
) -> list[NoticeRow]:
    """Reference, amount with its method, crypto quote and buyer: the top of a receipt report."""
    order_id = None if payment.is_wallet_topup else payment.order_id
    method = getattr(payment, "method", None) or (order.payment_method if order is not None else None)
    return [
        _reference_row(payment_id=payment.id, order_id=order_id),
        _amount_row(payment.amount, method),
        *_crypto_quote_rows(payment),
        *_buyer_rows(user, telegram_id),
    ]


async def _payment_purpose_rows(session: AsyncSession, payment: Payment, order: Order | None) -> list[NoticeRow]:
    """«نوع» and what was bought; a wallet top-up needs nothing more than its kind."""
    if payment.is_wallet_topup:
        return [NoticeRow("📦", "نوع", "شارژ کیف پول")]
    kind, detail_rows = await _pending_order_detail_rows(session, order, payment)
    return [NoticeRow("📦", "نوع", kind), *detail_rows]


async def notify_pending_approval(
    bot: Bot,
    session: AsyncSession,
    payment: Payment,
    user_tg_id: int | None,
    *,
    user_name: str | None = None,
    extra_note: str | None = None,
) -> None:
    user = await session.get(BotUser, payment.user_id) if payment.user_id else None
    _ = user_name  # kept for callers; the report is built from the user row
    order = await session.get(Order, payment.order_id) if payment.order_id and not payment.is_wallet_topup else None
    rows = [*_payment_head_rows(payment, order, user, user_tg_id), *await _payment_purpose_rows(session, payment, order)]
    card = NoticeCard(
        PENDING_REVIEW_TITLE, rows, notes=[extra_note or "", PENDING_REVIEW_HINT], photo=_receipt_photo(payment)
    )
    # Always payrev so shop staff can act on their own bot; ordrev is platform-only.
    shop_id = _payment_customer_shop_id(payment, order)
    markup = _merge_markups(
        _approval_markup(payment_id=payment.id),
        customer_markup(user_id=payment.user_id, service_id=None, shop_id=shop_id),
    )
    # A shop's wallet top-up is reviewed by that shop; only the platform's own top-ups are platform-only.
    await _dispatch_dual_notify(
        bot,
        session,
        "notify_pending_approval",
        card.text(),
        markup=markup,
        photo=_receipt_photo(payment),
        payment=payment,
        shop=not payment.is_wallet_topup or payment.wallet_shop_id is not None,
        rich=card.rich(),
    )


def _capacity_order_detail_rows(note: str) -> tuple[str, list[NoticeRow]]:
    """Kind and rows for a reseller capacity order, from its frozen entitlement."""
    from app.services.reseller_capacity_orders import describe, parse_note

    parsed = parse_note(note)
    rows = [NoticeRow("➕", "مقدار افزایش", describe(parsed))] if parsed is not None else []
    return "خرید ظرفیت نمایندگی", rows


def _package_order_detail_rows(note: str) -> tuple[str, list[NoticeRow]]:
    """Kind and rows for a reseller package renew/upgrade order."""
    from app.services.reseller_package_orders import parse_note, pays_difference

    parsed = parse_note(note)
    rows = [NoticeRow("📦", "شناسه پلن", str(parsed[0]))] if parsed is not None else []
    return "ارتقای پلن نمایندگی" if pays_difference(note) else "تمدید پلن نمایندگی", rows


async def _addon_order_detail_rows(
    session: AsyncSession, order: Order
) -> tuple[str, list[NoticeRow]] | None:
    """Describe the purchased entitlement from its snapshot, including its service."""
    from app.db.models import ServiceAddonPack
    from app.services.service_addons import (
        format_amount_label,
        kind_label,
        parse_addon_note,
    )

    note = (order.note or "").strip()
    if note.startswith("res_cap:"):
        return _capacity_order_detail_rows(note)
    if note.startswith("res_pkg:"):
        return _package_order_detail_rows(note)
    if not note.startswith("svc_addon:"):
        return None
    parsed = parse_addon_note(note)
    pack = None
    kind = amount = None
    service_id = order.service_id
    pack_id = None
    if parsed:
        pack_id, note_service_id, kind, amount = parsed
        pack = await session.get(ServiceAddonPack, pack_id)
        if pack and pack.owner_reseller_id != order.reseller_id:
            pack = None
        # A mismatched note must never disclose an unrelated service.
        if service_id != note_service_id:
            service_id = None
        if pack:
            kind = kind or pack.kind
            amount = amount if amount is not None else pack.amount
    label = (
        f"افزایش {kind_label(kind)}"
        if kind in {"volume", "duration"}
        else "افزایش حجم یا زمان"
    )
    pack_name = pack.name if pack else (f"#{pack_id}" if pack_id else "—")
    amount_text = format_amount_label(kind, amount) if kind in {"volume", "duration"} and amount is not None else ""
    rows = [_pack_row(pack_name, amount_text)]
    if service_id:
        labels = await order_service_labels(session, [(order, int(service_id))])
        rows.append(_service_row(labels[0]))
    else:
        rows.append(NoticeRow("🔗", "سرویس", "—"))
    return label, rows


def _compact(text: str) -> str:
    return "".join(normalize_digits(text).split()).replace("\u200c", "")


def _pack_row(pack_name: str, amount_text: str) -> NoticeRow:
    """The bought pack and its amount on one row; a name like «10 گیگ» already states the amount."""
    if amount_text and _compact(amount_text) not in _compact(pack_name):
        return NoticeRow("📦", "بسته", _joined(pack_name, amount_text), verbatim=True)
    return NoticeRow("📦", "بسته", pack_name, verbatim=True)


def _plain_detail_rows(detail_html: str) -> list[NoticeRow]:
    """«label: value» rows of a reseller plan's apply detail; its type and entry price are shown elsewhere."""
    rows: list[NoticeRow] = []
    for line in (detail_html or "").splitlines():
        plain = visible_text(line)
        if not plain or plain.startswith("نوع:") or plain.startswith("قیمت ورود:") or ":" not in plain:
            continue
        label, _, value = plain.partition(":")
        rows.append(NoticeRow("•", label.strip(), value.strip() or "—"))
    return rows


def child_request_rows(app: ResellerApplication) -> list[NoticeRow]:
    """What a request to a shop asks for, as it was agreed."""
    rows = [
        NoticeRow("💎", "پلن", app.agreed_name or "—", verbatim=True),
        NoticeRow("📊", "حجم", f"{format_number(app.agreed_gb)} گیگ"),
        NoticeRow("👥", "سقف کاربر", format_number(app.agreed_users) if app.agreed_users else "نامحدود"),
        NoticeRow("📅", "مدت", f"{format_number(app.agreed_days)} روز" if app.agreed_days else "بدون پایان جدا"),
    ]
    if app.requested_username:
        rows.append(NoticeRow("🪪", "نام کاربری درخواستی", app.requested_username, code=True, ltr=True))
    return rows


async def _reseller_app_detail_rows(session: AsyncSession, note: str) -> list[NoticeRow]:
    """Rows for a reseller application fee: the requested plan, its billing mode and terms."""
    from app.db.models import ResellerPlan
    from app.services.resellers import (
        format_reseller_plan_apply_detail,
        reseller_billing_mode_label,
        reseller_plan_mode_of,
    )

    rows: list[NoticeRow] = []
    try:
        app_id = int(note.split(":", 1)[1])
    except ValueError:
        app_id = 0
    app = await session.get(ResellerApplication, app_id) if app_id else None
    if app is not None and app.shop_id is not None:
        return child_request_rows(app)
    rplan = await session.get(ResellerPlan, app.plan_id) if app and app.plan_id else None
    if rplan is None:
        return [*rows, NoticeRow("💎", "پلن", "—")]
    rows.append(NoticeRow("💎", "پلن", rplan.name or "—", verbatim=True))
    rows.append(NoticeRow("🏷", "نوع", reseller_billing_mode_label(reseller_plan_mode_of(rplan))))
    if app.requested_username:
        rows.append(NoticeRow("🪪", "نام کاربری درخواستی", app.requested_username, code=True, ltr=True))
    detail = format_reseller_plan_apply_detail(rplan, currency=get_settings().currency)
    return [*rows, *_plain_detail_rows(detail)]


def _plan_purchase_rows(
    order: Order, plan: Any, qty: int, *, renewed_service: str | None = None
) -> tuple[str, list[NoticeRow]]:
    """Kind and rows for a plan purchase, renewal or wholesale order.

    The plan name already carries its volume and duration, so they get no rows of their own.
    """
    plan_name = (plan.name if plan else None) or "—"
    note = (order.note or "").strip()
    rows: list[NoticeRow] = []
    if note.startswith("renew:"):
        kind = renewal_label(note, renewal="تمدید اشتراک")
        if renewed_service:
            rows.append(_service_row(renewed_service))
    elif qty > 1 or note.startswith("wholesale:"):
        kind = "خرید عمده"
        rows.append(NoticeRow("📦", "تعداد", str(qty)))
    else:
        kind = "خرید اشتراک"
    return kind, [*rows, NoticeRow("💎", "پلن", plan_name, verbatim=True)]


async def _pending_order_detail_rows(
    session: AsyncSession,
    order: Order | None,
    payment: Payment | None,
) -> tuple[str, list[NoticeRow]]:
    """Return (kind_label, extra rows) describing what the receipt is for."""
    from app.db.models import Plan
    from app.services.orders import order_quantity

    _ = payment  # kept for callers; the order says what was bought
    if order is None:
        return "خرید اشتراک", [NoticeRow("ℹ️", "جزئیات", "سفارش در دسترس نیست")]
    addon_details = await _addon_order_detail_rows(session, order)
    if addon_details:
        return addon_details
    note = (order.note or "").strip()
    if note.startswith("reseller_app:"):
        kind = "درخواست پنل فروش" if order.reseller_id else "درخواست نمایندگی"
        return kind, await _reseller_app_detail_rows(session, note)
    plan = await session.get(Plan, order.plan_id) if order.plan_id else None
    renewed = await renewal_service_label(session, order)
    return _plan_purchase_rows(order, plan, order_quantity(order), renewed_service=renewed)


async def _pending_order_detail_lines(
    session: AsyncSession,
    order: Order | None,
    payment: Payment | None,
) -> tuple[str, list[str]]:
    """``_pending_order_detail_rows`` as Telegram HTML lines."""
    kind, rows = await _pending_order_detail_rows(session, order, payment)
    return kind, rows_html(rows)


async def notify_new_order(
    bot: Bot,
    session: AsyncSession,
    *,
    order: Order,
    user_tg_id: int | None,
    plan_name: str | None = None,
) -> None:
    user = await session.get(BotUser, order.user_id) if order.user_id else None
    rows, _ = await _order_rows(session, order, user, user_tg_id, plan_name=plan_name)
    card = NoticeCard("🛒 سفارش جدید", rows)
    await _dispatch_dual_notify(
        bot,
        session,
        "notify_new_order",
        card.text(),
        rich=card.rich(),
        markup=customer_markup(
            user_id=order.user_id,
            service_id=None,
            shop_id=order.reseller_id,
        ),
        order=order,
    )


async def notify_wallet_topup_ok(
    bot: Bot,
    session: AsyncSession,
    payment: Payment,
    user_tg_id: int | None,
) -> None:
    """Platform admins: a platform wallet top-up was credited.

    The key is platform-only, so a shop's top-up (``wallet_shop_id`` set) is never
    announced at all; its staff already reviewed or auto-approved it in their own bot.
    """
    if payment.wallet_shop_id is not None:
        return
    if not await notify_enabled(session, "notify_wallet_topup"):
        return
    user = await session.get(BotUser, payment.user_id) if payment.user_id else None
    card = NoticeCard(
        "💰 شارژ کیف پول",
        [
            _reference_row(payment_id=payment.id),
            _amount_row(payment.amount, getattr(payment, "method", None), icon="💵"),
            *_buyer_rows(user, user_tg_id),
            NoticeRow("✅", "وضعیت", "تأیید و واریز شد"),
        ],
    )
    await _dispatch_dual_notify(
        bot,
        session,
        "notify_wallet_topup",
        card.text(),
        rich=card.rich(),
        markup=customer_markup(
            user_id=payment.user_id,
            service_id=None,
            shop_id=None,
        ),
        payment=payment,
        shop=False,
    )


async def notify_new_ticket(
    bot: Bot,
    session: AsyncSession,
    *,
    ticket_id: int,
    subject: str,
    user_name: str | None,
    ticket_user_id: int | None = None,
    ticket_reseller_id: object = _TICKET_RID_UNSET,
) -> int:
    _ = user_name  # kept for callers; identity is built from the user row
    user = await session.get(BotUser, int(ticket_user_id)) if ticket_user_id else None
    if ticket_reseller_id is not _TICKET_RID_UNSET:
        shop_id = int(ticket_reseller_id) if ticket_reseller_id is not None else None
    else:
        from app.db.models import Ticket as TicketModel

        trow = await session.get(TicketModel, int(ticket_id))
        shop_id = int(trow.reseller_id) if trow is not None and trow.reseller_id else None
    card = NoticeCard(
        "🎫 تیکت جدید",
        [
            NoticeRow("🔢", "شماره", f"#{ticket_id}"),
            *_buyer_rows(user),
            NoticeRow("📝", "موضوع", subject or "—", verbatim=True),
        ],
    )
    return await _dispatch_dual_notify(
        bot,
        session,
        "notify_new_ticket",
        card.text(),
        rich=card.rich(),
        markup=ticket_action_markup(
            ticket_id,
            user_id=int(ticket_user_id) if ticket_user_id else None,
            shop_id=shop_id,
        ),
        ticket_user_id=ticket_user_id,
        ticket_reseller_id=ticket_reseller_id,
        replace_key=ticket_notice_key(ticket_id),
    )


async def notify_ticket_reminder(
    bot: Bot, session: AsyncSession, *, ticket_id: int, user_id: int, shop_id: int | None,
    subject: str, waiting_seconds: int,
) -> int:
    """Remind the ticket's own shop staff (or the platform admins) that it still waits for an answer."""
    user = await session.get(BotUser, int(user_id))
    card = NoticeCard(
        "⏰ تیکت بی‌پاسخ",
        [
            NoticeRow("🔢", "شماره", f"#{int(ticket_id)}"),
            *_buyer_rows(user),
            NoticeRow("📝", "موضوع", subject or "—", verbatim=True),
            NoticeRow("⏳", "در انتظار پاسخ", format_uptime(waiting_seconds)),
        ],
    )
    return await _dispatch_dual_notify(
        bot,
        session,
        "notify_new_ticket",
        card.text(),
        rich=card.rich(),
        markup=ticket_action_markup(int(ticket_id), user_id=int(user_id), shop_id=shop_id),
        ticket_user_id=int(user_id),
        ticket_reseller_id=shop_id,
        replace_key=ticket_notice_key(int(ticket_id)),
    )


@keeps_sent
async def _deliver_staff_answer(
    bot: Bot, session: AsyncSession, chat_id: int, ticket_id: int, *, subject: str | None,
    answer: StaffAnswer | None, card: NoticeCard, markup: InlineKeyboardMarkup,
) -> tuple[Message | None, bool]:
    """Give the customer a staff answer: the message that carries it, and whether that is a notice.

    A customer with the ticket's screen open gets a plain answer inside that screen, sent again at
    the bottom so it arrives with a sound. A formatted answer or a file still comes as its own
    message, and the open screen is brought up to date silently.
    """
    if answer is not None and answer.needs_message:
        sent = await send_staff_answer(bot, chat_id, ticket_id=ticket_id, subject=subject, answer=answer, markup=markup)
        await refresh_screens(bot, session, ticket_id, [chat_id], kind=CUSTOMER_SCREEN)
        return sent, True
    screen = await resend_screen(bot, session, ticket_id, chat_id, kind=CUSTOMER_SCREEN)
    if screen is not None:
        return screen, False
    return await _send_card(bot, chat_id, card, markup), True


async def notify_ticket_message(
    bot: Bot,
    session: AsyncSession,
    *,
    ticket_id: int,
    subject: str | None,
    body: str,
    from_staff: bool,
    ticket_user_id: int,
    actor_name: str | None = None,
    ticket_reseller_id: object = _TICKET_RID_UNSET,
    answer: StaffAnswer | None = None,
) -> Message | None:
    """Notify the other party of a ticket reply with «نمایش و پاسخ» / «بستن».

    The notice names the ticket and its subject only; the message itself is read in the ticket's
    conversation screen. For a staff reply returns the customer's message (None when it did not
    arrive); a staff file in ``answer`` goes as that file instead of the rich card.
    """
    _ = body  # a notice names the ticket and its subject; «نمایش و پاسخ» opens the conversation
    if from_staff:
        markup = ticket_action_markup(ticket_id, for_customer=True)
        user = await session.get(BotUser, int(ticket_user_id))
        if not user or not user.telegram_id:
            return None
        reply_card = NoticeCard(
            "💬 پاسخ پشتیبانی",
            [
                NoticeRow("🔢", "تیکت", f"#{ticket_id}"),
                NoticeRow("📝", "موضوع", subject or "—", verbatim=True),
            ],
        )
        send_bot = bot
        close_bot = False
        if ticket_reseller_id is not _TICKET_RID_UNSET:
            rid = int(ticket_reseller_id) if ticket_reseller_id is not None else None
        else:
            from app.db.models import Ticket as TicketModel

            trow = await session.get(TicketModel, int(ticket_id))
            rid = int(trow.reseller_id) if trow is not None and trow.reseller_id else None
        if rid:
            from app.services.reseller_bots import open_notify_bot_for_reseller

            shop_bot, should_close = await open_notify_bot_for_reseller(session, int(rid))
            if shop_bot is not None:
                send_bot = shop_bot
                close_bot = should_close
        sent: Message | None = None
        is_notice = True
        try:
            sent, is_notice = await _deliver_staff_answer(send_bot, session, int(user.telegram_id), int(ticket_id),
                                               subject=subject, answer=answer, card=reply_card, markup=markup)
        except Exception:
            logger.debug("notify_ticket_message: ignored failure", exc_info=True)
        try:
            if sent is not None and is_notice:
                await replace_notices(session, send_bot, customer_notice_key(int(ticket_id)), [sent])
            await retire_answered_notices(session, send_bot, int(ticket_id))
        finally:
            if close_bot:
                try:
                    await send_bot.session.close()
                except Exception:
                    logger.debug("notify_ticket_message: ignored failure", exc_info=True)
        return sent

    _ = actor_name  # kept for callers; identity is built from the user row
    opener = await session.get(BotUser, int(ticket_user_id)) if ticket_user_id else None
    if ticket_reseller_id is not _TICKET_RID_UNSET:
        shop_id = int(ticket_reseller_id) if ticket_reseller_id is not None else None
    else:
        from app.db.models import Ticket as TicketModel

        trow = await session.get(TicketModel, int(ticket_id))
        shop_id = int(trow.reseller_id) if trow is not None and trow.reseller_id else None
    card = NoticeCard(
        "🎫 پیام جدید تیکت",
        [
            NoticeRow("🔢", "تیکت", f"#{ticket_id}"),
            *_buyer_rows(opener),
            NoticeRow("📝", "موضوع", subject or "—", verbatim=True),
        ],
    )
    await _dispatch_dual_notify(
        bot,
        session,
        "notify_new_ticket",
        card.text(),
        rich=card.rich(),
        markup=ticket_action_markup(
            ticket_id,
            user_id=int(ticket_user_id) if ticket_user_id else None,
            shop_id=shop_id,
        ),
        ticket_user_id=ticket_user_id,
        ticket_reseller_id=ticket_reseller_id,
        replace_key=ticket_notice_key(ticket_id),
        live_ticket_id=int(ticket_id),
    )
    return None


def _receipt_photo(payment: Payment) -> str | None:
    """The receipt as a Telegram file id; a text receipt and markers («stars:…», «card_auto:…») are not photos."""
    file_id = (payment.receipt_file_id or "").strip()
    return file_id if file_id and ":" not in file_id and not is_text_receipt(payment) else None


VOID_CALLBACK_PREFIX = "payvoid:v:"


def customer_markup(
    *,
    user_id: int | None,
    service_id: int | None,
    shop_id: int | None,
    void_payment_id: int | None = None,
) -> InlineKeyboardMarkup | None:
    """Buttons from a staff notice to the customer, their service and the payment's void flow.

    The platform bot opens the platform customer card and the service card; a shop bot only has the
    shop's customer card (``res:user``), so it never offers a service screen it cannot open. «رد درخواست»
    opens the existing void card (reason, confirmation, then the order is cancelled and the service
    disabled); that flow re-checks the staff member's permission on every step.
    """
    rows: list[list[InlineKeyboardButton]] = []
    if user_id and shop_id:
        rows.append([InlineKeyboardButton(text="👤 کاربر", callback_data=f"res:user:{int(user_id)}")])
    elif user_id:
        row = [InlineKeyboardButton(text="👤 کاربر", callback_data=f"adm:users:view:{int(user_id)}")]
        if service_id:
            row.append(
                InlineKeyboardButton(text="📦 سرویس", callback_data=f"adm:users:svc:{int(user_id)}:{int(service_id)}")
            )
        rows.append(row)
    if void_payment_id:
        rows.append(
            [InlineKeyboardButton(text="↩️ رد درخواست", callback_data=f"{VOID_CALLBACK_PREFIX}{int(void_payment_id)}")]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def _shop_may_void(session: AsyncSession, shop_id: int | None) -> bool:
    """The void flow re-checks ``payment_void`` for a shop's staff, so the button is offered only to a shop that has it."""
    if shop_id is None:
        return True
    from app.services.resellers import get_reseller_profile, has_bot_perm

    profile = await get_reseller_profile(session, int(shop_id))
    return profile is not None and has_bot_perm(profile, "payment_void")


async def notify_auto_approve(
    bot: Bot,
    session: AsyncSession,
    payment: Payment,
    *,
    reason: str | None = None,
) -> None:
    """Tell the payment's staff an automatic approval happened, with the receipt and the customer's service."""
    user = await session.get(BotUser, payment.user_id) if payment.user_id else None
    order = await session.get(Order, payment.order_id) if payment.order_id else None
    if order is not None:
        # Delivery set the service id after this session first loaded the order.
        await session.refresh(order)
    # The title already says it was approved automatically, so no «نتیجه» row repeats it.
    rows = [*_payment_head_rows(payment, order, user), *await _payment_purpose_rows(session, payment, order)]
    if reason:
        rows.append(NoticeRow("⏱", "علت", reason, verbatim=True))
    card = NoticeCard("⚡ تأیید خودکار", rows, photo=_receipt_photo(payment))
    shop_id = payment.wallet_shop_id if payment.is_wallet_topup else (order.reseller_id if order else None)
    is_agency_fee = bool(order and (order.note or "").startswith("reseller_app:"))
    # Local import: payment_voids imports services that import this module.
    from app.services.payment_voids import offers_void

    can_void = offers_void(payment, order) and await _shop_may_void(session, shop_id)

    await _dispatch_dual_notify(
        bot,
        session,
        "notify_auto_approve",
        card.text(),
        markup=customer_markup(
            user_id=payment.user_id,
            service_id=None if is_agency_fee or order is None else order.service_id,
            shop_id=shop_id,
            void_payment_id=payment.id if can_void else None,
        ),
        photo=_receipt_photo(payment),
        payment=payment,
        shop=not payment.is_wallet_topup or payment.wallet_shop_id is not None,
        rich=card.rich(),
    )


async def notify_verifier_rejected(bot: Bot, session: AsyncSession, payment: Payment) -> None:
    """Tell the shop's staff the external verifier rejected an order's receipt, so a wrong no is noticed."""
    user = await session.get(BotUser, payment.user_id)
    order = await session.get(Order, payment.order_id) if payment.order_id else None
    rows = [*_payment_head_rows(payment, order, user), *await _payment_purpose_rows(session, payment, order)]
    card = NoticeCard(
        "⛔ رد خودکار", rows, photo=_receipt_photo(payment),
        notes=["سرویس بررسی رسید این پرداخت را رد کرد و سفارش بسته شد. اگر اشتباه است با مشتری تماس بگیرید."],
    )
    await _dispatch_dual_notify(
        bot, session, "notify_auto_approve", card.text(),
        markup=customer_markup(user_id=payment.user_id, service_id=None, shop_id=order.reseller_id if order else None),
        photo=_receipt_photo(payment), payment=payment, rich=card.rich(),
    )


async def notify_settlement_review(
    session: AsyncSession,
    payment: Payment,
    *,
    shop_id: int | None,
    reason: str,
    title: str = "⚠️ پرداخت «بزن به کارت» نیاز به بررسی دارد",
    recheck_settlement_id: int | None = None,
) -> int:
    """Tell staff an automatic settlement needs a person — never approve from this notice.

    ``payrev:ok`` on a still-pending payment would call ``execute_payment_approve`` and
    could credit a mismatched BBC/PSP amount. This notice only opens the customer card;
    staff resolve the settlement from the finance review queue. ``recheck_settlement_id`` adds a button that
    asks the gateway again, for a payment the gateway itself still reviews.
    """
    # Local import: app.bot imports the handler modules, which import this module.
    from app.bot import create_bot
    from app.bot.settlement_recheck_entries import recheck_button

    user = await session.get(BotUser, payment.user_id) if payment.user_id else None
    rows = [
        _reference_row(payment_id=payment.id, order_id=payment.order_id),
        NoticeRow("💰", "مبلغ", format_toman(payment.amount, get_settings().currency)),
        *_buyer_rows(user),
    ]
    card = NoticeCard(title, rows, notes=[reason])
    # No payment= : avoid remember_review_message / commit mid-notice for a non-receipt flow.
    markup = customer_markup(user_id=payment.user_id, service_id=None, shop_id=shop_id)
    if recheck_settlement_id is not None:
        customer_rows = markup.inline_keyboard if markup else []
        markup = InlineKeyboardMarkup(inline_keyboard=[[recheck_button(recheck_settlement_id)], *customer_rows])
    bot = create_bot()
    try:
        # The settlement's shop is passed as the explicit scope, so shop events never reach platform admins.
        return await _dispatch_dual_notify(
            bot,
            session,
            "notify_pending_approval",
            card.text(),
            markup=markup,
            ticket_reseller_id=shop_id,
            rich=card.rich(),
        )
    finally:
        await bot.session.close()


def _stars_refund_status(*, refunded: bool, held: bool) -> str:
    if refunded:
        return "انجام شد"
    if held:
        return "نگه داشته شد — پس از بررسی تحویل دستی تصمیم بگیرید"
    return "ناموفق — دستی بررسی شود"


async def notify_stars_delivery_failed(
    bot: Bot,
    session: AsyncSession,
    payment: Payment,
    *,
    telegram_id: int,
    charge_id: str | None,
    refunded: bool,
    error: str,
    held: bool = False,
) -> int:
    """Staff of the payment's shop (platform admins for the platform): a paid Stars
    payment could not be delivered; never reaches another shop's or the platform's staff."""
    card = NoticeCard(
        "⚠️ تحویل استارز ناموفق",
        [
            NoticeRow("🧾", "پرداخت", f"#{payment.id}"),
            NoticeRow("👤", "کاربر", str(int(telegram_id)), code=True, ltr=True),
            NoticeRow("🔖", "شناسهٔ پرداخت", charge_id or "—", code=True, ltr=True),
            NoticeRow("↩️", "بازگشت استارز", _stars_refund_status(refunded=refunded, held=held)),
        ],
        notes=[f"<code>{html.escape(error[:300])}</code>"],
    )
    order = await session.get(Order, payment.order_id) if payment.order_id else None
    shop_id = _payment_customer_shop_id(payment, order)
    markup = customer_markup(user_id=payment.user_id, service_id=None, shop_id=shop_id)
    # A delivery failure, not a review request: no approve buttons to keep in sync.
    return await _dispatch_dual_notify(
        bot,
        session,
        "notify_panel_delivery_failures",
        card.text(),
        markup=markup,
        payment=payment,
        rich=card.rich(),
    )


def wireguard_missing_card(detail: str, *, username: str | None = None) -> NoticeCard:
    """What went wrong (Telegram HTML) under the panel username it happened for, which staff copy."""
    rows = [NoticeRow("🧾", "سرویس", username, code=True, ltr=True)] if username else []
    return NoticeCard("⚠️ فایل WireGuard تحویل نشد", rows, notes=[detail])


async def notify_wireguard_missing(
    bot: Bot, session: AsyncSession, detail: str, *, username: str | None = None
) -> int:
    """Platform admins: a customer who should get WireGuard files got none."""
    card = wireguard_missing_card(detail, username=username)
    return await _dispatch_dual_notify(
        bot,
        session,
        "notify_panel_delivery_failures",
        card.text(),
        shop=False,
        rich=card.rich(),
    )


async def notify_approved_delivery_stuck(
    bot: Bot,
    session: AsyncSession,
    payment: Payment,
    user_tg_id: int | None,
    *,
    error: str = "",
) -> None:
    """Payment is APPROVED but delivery/send failed — resume or resend only.

    Phase 1: button is ``payrev:go`` (ادامه تحویل) or ``payrev:send`` (ارسال
    مجدد پیام) from diagnosis — never reject, never a false approve claim.
    """
    from app.bot import keyboards as kb
    from app.db.models import Order
    from app.services.payment_review_diag import diagnose_payment_review

    settings = get_settings()
    user = await session.get(BotUser, payment.user_id) if payment.user_id else None
    order = (
        await session.get(Order, int(payment.order_id)) if payment.order_id else None
    )
    diag = await diagnose_payment_review(session, payment, order=order)
    action = diag.preferred_action
    if action not in {"resume", "resend"}:
        # Fallback: incomplete work → resume; otherwise Telegram resend.
        action = "resend" if diag.has_service else "resume"
    err = (error or "").strip()
    if len(err) > 180:
        err = err[:177] + "…"
    action_hint = (
        "فقط پیام تحویل دوباره ارسال می‌شود — تأیید یا ساخت سرویس جدید نیست."
        if action == "resend"
        else "پرداخت دوباره‌تأیید نمی‌شود — فقط تحویل/شارژ ناقص ادامه می‌یابد."
    )
    rows = [
        _reference_row(payment_id=payment.id, order_id=payment.order_id),
        NoticeRow("💰", "مبلغ", format_toman(payment.amount, settings.currency)),
        *_buyer_rows(user, user_tg_id),
        NoticeRow("✅", "وضعیت پرداخت", "تأیید شده"),
        NoticeRow("⚠️", "تشخیص", diag.label_fa),
    ]
    if err:
        rows.append(NoticeRow("📝", "خطا", err, verbatim=True))
    follow_up = staff_follow_up_note(order, payment) if order is not None else ""
    card = NoticeCard(
        "⚠️ تحویل پس از تأیید ناقص ماند", rows, notes=[action_hint, follow_up], photo=_receipt_photo(payment)
    )
    markup = kb.payment_action_markup(int(payment.id), action=action)
    await _dispatch_dual_notify(
        bot,
        session,
        "notify_pending_approval",
        card.text(),
        markup=markup,
        photo=_receipt_photo(payment),
        payment=payment,
        shop=not payment.is_wallet_topup or payment.wallet_shop_id is not None,
        rich=card.rich(),
    )


AUTO_RECOVERY_KEY = "notify_pending_approval"


async def notify_auto_recovery_closed(
    bot: Bot,
    session: AsyncSession,
    *,
    order: Order,
    refunded: int | None,
    reason: str,
) -> None:
    """Tell the order's own staff that automatic delivery ended without delivering.

    ``refunded`` is the amount returned to the customer's wallet; ``None`` means nothing was
    refunded because the panel may already hold the change, so a person must check it.
    """
    settings = get_settings()
    user = await session.get(BotUser, order.user_id) if order.user_id else None
    kind = "تمدید" if is_renewal_order(order) else "خرید سرویس"
    rows = [
        NoticeRow("🛒", "سفارش", f"#{order.id}"),
        NoticeRow("📦", "نوع", kind),
        *await _renewal_service_rows(session, order),
        *_buyer_rows(user),
        NoticeRow("📝", "علت", reason, verbatim=True),
    ]
    if refunded is not None:
        rows.append(NoticeRow("↩️", "برگشت به کیف پول", format_toman(refunded, settings.currency)))
        title = "↩️ تحویل انجام نشد؛ مبلغ برگشت داده شد"
        hint = "سفارش لغو شد و مشتری از بازگشت مبلغ باخبر شد. کاری لازم نیست."
    else:
        title = "⛔ تحویل خودکار متوقف شد؛ بررسی دستی لازم است"
        hint = (
            "شاید تغییر در پاسارگارد اعمال شده باشد، پس مبلغ خودکار برنگشت. سرویس را در پنل بررسی کنید و از "
            "«تحویل ناموفق» یکی از «تحویل دستی انجام شد» یا «لغو و بازگشت وجه» را بزنید."
        )
    card = NoticeCard(title, rows, notes=[hint])
    await _dispatch_dual_notify(
        bot,
        session,
        AUTO_RECOVERY_KEY,
        card.text(),
        markup=customer_markup(user_id=order.user_id, service_id=order.service_id, shop_id=order.reseller_id),
        order=order,
        rich=card.rich(),
    )


def build_qr_caption(
    *,
    sub_url: str,
    ui: dict[str, str] | None = None,
    info: dict | None = None,
    data_limit: float | int | None = None,
    expire: Any = None,
    username: str | None = None,
) -> tuple[str, dict]:
    """
    Full QR caption: custom template (optional) + link + volume + expire.
    Telegram caption limit is 1024 chars.

    Returns ``(caption, send_kw)`` — ``send_kw`` carries entities when the
    custom caption was packed with premium emoji.
    """
    from app.services.rich_text import outbound_setting_text, rich_plain_text

    ui = ui or {}
    custom_raw = ui.get("qr_caption")
    custom_plain = rich_plain_text(custom_raw).strip()
    custom_text = ""
    custom_kw: dict = {}
    if custom_plain:
        try:
            custom_text, custom_kw = outbound_setting_text(
                custom_raw, domain=DOMAIN_QR, url=sub_url
            )
        except Exception:
            custom_text = custom_plain
            custom_kw = {}

    used = None
    limit = data_limit
    exp = expire
    uname = username
    if info:
        used = info.get("used_traffic")
        if limit is None:
            limit = info.get("data_limit")
        if exp is None:
            exp = info.get("expire")
        if not uname:
            uname = info.get("username")

    rich = bool(custom_kw.get("entities"))
    lines: list[str] = []
    if custom_text:
        lines.append(custom_text)
    else:
        lines.append("📱 <b>QR اشتراک</b>")
        lines.append("<i>با دوربین اسکن کنید یا در کلاینت Import کنید</i>")

    lines.append("")
    if uname:
        from app.services.formatting import copyable

        lines.append(f"👤 {uname}" if rich else f"👤 {copyable(uname)}")
    if isinstance(info, dict) and info.get("status"):
        from app.services.formatting import status_label_plain

        label = status_label_plain(info["status"])
        lines.append(f"📶 وضعیت: {label}" if rich else f"📶 وضعیت: <b>{label}</b>")
    if used is not None or limit is not None:
        vol = (
            format_bytes_ratio(used, limit, joiner=" از ")
            if used is not None
            else format_bytes(limit)
        )
        lines.append(f"📦 حجم: {vol}" if rich else f"📦 حجم: <b>{vol}</b>")
    if exp is not None or info is not None:
        from app.services.formatting import hold_duration_from_info

        status = info.get("status") if isinstance(info, dict) else None
        hold_dur = hold_duration_from_info(info) if isinstance(info, dict) else None
        exp_label = format_expire(exp, status=status, expire_duration=hold_dur)
        lines.append(
            f"⏱ زمان: {exp_label}" if rich else f"⏱ زمان: <b>{exp_label}</b>"
        )
    # Honor panel toggle «نمایش لینک در کپشن QR» (same as delivery text path)
    from app.services.formatting import copyable
    from app.services.users import on as _on

    if _on(ui.get("show_sub_link_in_text", "1")):
        lines.append("")
        lines.append("🔗 لینک اشتراک:")
        lines.append(sub_url if rich else copyable(sub_url))
    caption = "\n".join(lines).strip()[:1024]
    if rich and custom_text and caption.startswith(custom_text):
        # Entities already cover the custom prefix; trailing lines are plain.
        return caption, custom_kw
    if rich and custom_kw.get("entities") and not caption.startswith(custom_text or ""):
        # Should not happen; drop entities rather than mis-offset.
        return caption, {}
    return caption, custom_kw if rich else {}


# —— Account moderation notices (block / role / revoke / delete) ——

ROLE_LABELS_FA: dict[str, str] = {
    "user": "کاربر",
    "reseller": "نماینده",
    "admin": "مدیر",
    "pg_staff": "ادمین پاسارگارد",
}

_EVENT_TITLES_FA: dict[str, str] = {
    "block": "🚫 حساب شما مسدود شد",
    "unblock": "✅ مسدودیت برداشته شد",
    "role": "🔄 نقش شما تغییر کرد",
    "reseller_revoke": "❌ نمایندگی شما حذف شد",
    "user_delete": "🗑 حساب کاربری حذف شد",
    "account_hold": "⛔ حساب شما غیرفعال شد",
    "account_release": "✅ حساب شما دوباره فعال شد",
    "shop_hold": "⛔ نمایندگی شما غیرفعال شد",
    "shop_release": "✅ نمایندگی شما دوباره فعال شد",
}

_EVENT_ADMIN_TITLES_FA: dict[str, str] = {
    "block": "🚫 مسدودسازی کاربر",
    "unblock": "✅ رفع مسدودی کاربر",
    "role": "🔄 تغییر نقش کاربر",
    "reseller_revoke": "❌ لغو نمایندگی",
    "user_delete": "🗑 حذف کاربر",
    "account_hold": "⛔ غیرفعال‌سازی حساب با سرویس‌ها",
    "account_release": "✅ فعال‌سازی دوبارهٔ حساب",
    "shop_hold": "⛔ غیرفعال‌سازی کامل نماینده",
    "shop_release": "✅ فعال‌سازی دوبارهٔ نماینده",
}

# What the person reads for each account-hold event; the reason is added below it.
_HOLD_SUBJECT_LINES_FA: dict[str, str] = {
    "account_hold": "دسترسی شما به ربات و همهٔ سرویس‌هایتان تا اطلاع بعدی خاموش است.",
    "account_release": "حساب شما دوباره فعال شد و سرویس‌هایی که خاموش شده بودند روشن شدند.",
    "shop_hold": "ربات فروشگاه، پنل و همهٔ کاربران نمایندگی شما تا اطلاع بعدی خاموش است.",
    "shop_release": "نمایندگی شما دوباره فعال شد؛ ربات، پنل و کاربرانی که خاموش شده بودند روشن شدند.",
}


def role_label_fa(role: str | None) -> str:
    key = (role or "").strip()
    return ROLE_LABELS_FA.get(key, key or "—")


def actor_label_from_staff(staff: dict | None) -> str | None:
    if not staff:
        return None
    for key in ("username", "name", "full_name", "web_username"):
        val = (staff.get(key) or "").strip() if isinstance(staff.get(key), str) else ""
        if val:
            return val
    role = staff.get("role")
    if role:
        return role_label_fa(str(role))
    return "ادمین پنل"


def format_account_edit_subject(
    *,
    event: str,
    reason: str | None = None,
    old_role: str | None = None,
    new_role: str | None = None,
) -> str:
    """HTML message for the affected user."""
    reason = (reason or "").strip()
    title = _EVENT_TITLES_FA.get(event, "ℹ️ به‌روزرسانی حساب")
    lines: list[str] = []

    if event == "block":
        lines.append("دسترسی شما به ربات فعلاً غیرفعال است.")
    elif event == "unblock":
        lines.append("حساب شما دوباره فعال شد و می‌توانید از ربات استفاده کنید.")
    elif event == "role":
        lines.append(kv_line("📌", "نقش قبلی", role_label_fa(old_role)))
        lines.append(kv_line("📌", "نقش جدید", role_label_fa(new_role)))
    elif event == "reseller_revoke":
        lines.append("دسترسی پنل نماینده و ادمین پاسارگارد مرتبط لغو شده است.")
        lines.append("نقش شما به «کاربر» برگشت.")
    elif event == "user_delete":
        lines.append("حساب و داده‌های مرتبط شما از ربات حذف شد.")
    elif event in _HOLD_SUBJECT_LINES_FA:
        lines.append(_HOLD_SUBJECT_LINES_FA[event])
    else:
        lines.append("وضعیت حساب شما به‌روز شد.")

    if reason:
        lines.append("")
        lines.append(kv_line("📝", "علت", html.escape(reason)))
    lines.append("")
    lines.append("در صورت نیاز با پشتیبانی در ارتباط باشید.")
    return format_message(title, "\n".join(lines))


_ACCOUNT_EDIT_ACTIONS_FA = {
    "block": ("📌", "وضعیت", "مسدود شد"),
    "unblock": ("📌", "وضعیت", "رفع مسدودی"),
    "reseller_revoke": ("📌", "عملیات", "لغو نمایندگی"),
    "user_delete": ("📌", "عملیات", "حذف کامل حساب"),
}


def _account_edit_action_rows(event: str, old_role: str | None, new_role: str | None) -> list[NoticeRow]:
    if event == "role":
        return [NoticeRow("📤", "از", role_label_fa(old_role)), NoticeRow("📥", "به", role_label_fa(new_role))]
    if event in _ACCOUNT_EDIT_ACTIONS_FA:
        return [NoticeRow(*_ACCOUNT_EDIT_ACTIONS_FA[event])]
    if event in _EVENT_ADMIN_TITLES_FA and event in _HOLD_SUBJECT_LINES_FA:
        return [NoticeRow("📌", "عملیات", _EVENT_ADMIN_TITLES_FA[event].split(" ", 1)[-1])]
    return []


def account_edit_admin_card(
    *,
    event: str,
    user: BotUser,
    reason: str | None = None,
    old_role: str | None = None,
    new_role: str | None = None,
    actor: str | None = None,
) -> NoticeCard:
    """The platform admins' copy: who, their role, what changed, why and by whom."""
    rows = [*_buyer_rows(user), NoticeRow("🏷", "نقش فعلی", role_label_fa(user.role))]
    rows += _account_edit_action_rows(event, old_role, new_role)
    reason = (reason or "").strip()
    if reason:
        rows.append(NoticeRow("📝", "علت", reason, verbatim=True))
    if actor:
        rows.append(NoticeRow("🛠", "توسط", actor, verbatim=True))
    return NoticeCard(_EVENT_ADMIN_TITLES_FA.get(event, "ℹ️ ویرایش حساب"), rows)


def format_account_edit_admin(
    *,
    event: str,
    user: BotUser,
    reason: str | None = None,
    old_role: str | None = None,
    new_role: str | None = None,
    actor: str | None = None,
) -> str:
    """HTML mirror for platform admins."""
    return account_edit_admin_card(
        event=event, user=user, reason=reason, old_role=old_role, new_role=new_role, actor=actor
    ).text()


@keeps_sent
async def _send_via_shop_bot(
    session: AsyncSession, shop_id: int, chat_id: int, text: str, *, markup: InlineKeyboardMarkup | None = None
) -> bool:
    from app.services.reseller_bots import open_notify_bot_for_reseller

    shop_bot, should_close = await open_notify_bot_for_reseller(session, int(shop_id))
    if shop_bot is None:
        return False
    try:
        await shop_bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=markup)
        return True
    except Exception:
        logging.getLogger(__name__).warning("account edit notice via shop bot failed shop=%s", shop_id, exc_info=True)
        return False
    finally:
        if should_close:
            await shop_bot.session.close()


@keeps_sent
async def _send_to_user_chat(
    session: AsyncSession,
    user: BotUser,
    text: str,
    *,
    shop_id: int | None = None,
    markup: InlineKeyboardMarkup | None = None,
) -> bool:
    """Notify the user via main bot and, when available, their shop/reseller bot.

    Block / unblock / delete / role messages must reach Telegram even if the person
    primarily uses a dedicated shop bot — and vice versa. A notice a shop sends
    (``shop_id``) goes through that shop's bot only.
    """
    if not user.telegram_id:
        return False
    if shop_id is not None:
        return await _send_via_shop_bot(session, shop_id, int(user.telegram_id), text, markup=markup)
    from app.bot import create_bot
    from app.services.reseller_bots import open_notify_bot_for_reseller

    chat_id = int(user.telegram_id)
    sent = False
    tokens_used: set[str] = set()

    # 1) Always try the main platform bot
    try:
        bot = create_bot()
        try:
            await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=markup)
            sent = True
            tok = getattr(bot, "token", None)
            if tok:
                tokens_used.add(str(tok))
        finally:
            await bot.session.close()
    except Exception:
        logger.debug("_send_to_user_chat: ignored failure", exc_info=True)

    # 2) Also shop bot: customer of a shop, or own reseller dedicated bot
    shop_targets: list[int] = []
    reseller_id = getattr(user, "reseller_id", None)
    if reseller_id:
        shop_targets.append(int(reseller_id))
    if getattr(user, "role", None) == "reseller" and int(user.id) not in shop_targets:
        shop_targets.append(int(user.id))

    for rid in shop_targets:
        shop_bot = None
        should_close = False
        try:
            shop_bot, should_close = await open_notify_bot_for_reseller(session, rid)
            if shop_bot is None:
                continue
            tok = str(getattr(shop_bot, "token", "") or "")
            if tok and tok in tokens_used:
                continue
            await shop_bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=markup)
            sent = True
            if tok:
                tokens_used.add(tok)
        except Exception:
            logger.debug("_send_to_user_chat: ignored failure", exc_info=True)
        finally:
            if should_close and shop_bot is not None:
                try:
                    await shop_bot.session.close()
                except Exception:
                    logger.debug("_send_to_user_chat: ignored failure", exc_info=True)

    return sent


def _account_edit_markup(event: str) -> InlineKeyboardMarkup | None:
    """Support under a revoked agency or a disabled account; other edits have nothing to follow up in the bot."""
    return support_markup() if event in {"reseller_revoke", "account_hold", "shop_hold"} else None


async def notify_account_edit(
    session: AsyncSession,
    *,
    user: BotUser,
    event: str,
    reason: str | None = None,
    old_role: str | None = None,
    new_role: str | None = None,
    actor: str | None = None,
    notify_subject: bool = True,
    shop_id: int | None = None,
) -> dict[str, bool]:
    """Notify the affected user and (optionally) platform admins.

    ``shop_id`` is the shop whose staff made the edit: the customer hears it from that
    shop's bot only and platform admins get no copy, so a shop's customer actions never
    leave the shop. Returns ``{"subject": bool, "admins": bool}``.
    """
    result = {"subject": False, "admins": False}
    reason = (reason or "").strip() or None

    subject_text = format_account_edit_subject(
        event=event,
        reason=reason,
        old_role=old_role,
        new_role=new_role,
    )
    admin_card = account_edit_admin_card(
        event=event,
        user=user,
        reason=reason,
        old_role=old_role,
        new_role=new_role,
        actor=actor,
    )

    if notify_subject:
        result["subject"] = await _send_to_user_chat(
            session, user, subject_text, shop_id=shop_id, markup=_account_edit_markup(event)
        )

    if shop_id is None and await notify_enabled(session, "notify_account_edits"):
        try:
            from app.bot import create_bot

            bot = create_bot()
            try:
                await _send_admins(
                    bot, admin_card.text(),
                    markup=customer_markup(user_id=user.id, service_id=None, shop_id=None),
                    rich=admin_card.rich(),
                )
                result["admins"] = True
            finally:
                await bot.session.close()
        except Exception:
            result["admins"] = False

    return result


async def notify_service_emergency(bot: Bot, session: AsyncSession, request: ServiceEmergency) -> int:
    """Ask the request's own shop staff (or the platform admins) to approve an emergency service."""
    user = await session.get(BotUser, int(request.user_id))
    service = await session.get(UserService, int(request.service_id))
    service_name = getattr(service, "pg_username", None)
    card = NoticeCard(
        "🆘 درخواست سرویس اضطراری",
        [
            NoticeRow("🔢", "شماره", f"#{int(request.id)}"),
            *_buyer_rows(user),
            NoticeRow("📦", "سرویس", service_name or "—", ltr=bool(service_name)),
            NoticeRow("🎁", "هدیه", f"{to_fa_digits(request.gb)} گیگ و {to_fa_digits(request.hours)} ساعت"),
        ],
    )
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ تأیید", callback_data=f"emg:ok:{int(request.id)}"),
        InlineKeyboardButton(text="❌ رد", callback_data=f"emg:no:{int(request.id)}"),
    ]])
    return await _dispatch_dual_notify(
        bot, session, "notify_service_emergency", card.text(), markup=markup,
        ticket_user_id=int(request.user_id), ticket_reseller_id=request.shop_id, rich=card.rich(),
        replace_key=emergency_replace_key(request.id),
    )
