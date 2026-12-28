"""Shop bot: a representative's sub-representatives. List, card, volume, login, Telegram link, on/off.

The acting representative comes from the bot the update arrived on; the id in a callback is
checked against its own sub-representatives by ``representative_desk`` on every tap.
"""

from __future__ import annotations

import html
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.form_wizard import BotContext, start_callback, start_wizard
from app.bot.handlers.child_renewal_bot import renewal_wizard
from app.bot.handlers.reseller_reps import (
    CREATE_WIZARD,
    END_WIZARD,
    GROUPS_WIZARD,
    PERMISSIONS_WIZARD,
    REMOVE_WIZARD,
    SHARE_WIZARD,
    assert_form_opens,
    child_manager,
    child_staff,
    login_text,
    telegram_text,
)
from app.bot.hold_buttons import shop_hold_button
from app.bot.list_pages import PAGE_SUFFIX, Page, page_line, page_number, pager_row
from app.bot.nav_inline import present_nav_panel
from app.bot.reseller_hub_groups import back_callback_for
from app.bot.sub_representative_entries import (
    CHILD_PREFIX,
    PACKAGES_CALLBACK,
    PANEL_CALLBACK,
    REQUESTS_CALLBACK,
    SALES_CALLBACK,
)
from app.db.models import BotUser
from app.services import representative_desk as desk
from app.services.account_hold_actions import may_hold_shops
from app.services.child_application_desk import own_waiting_count
from app.services.date_display import format_date
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_number
from app.services.principal_lifecycle import PrincipalLifecycleError
from app.services.representative_rights import CreationState, staff_may_manage_children
from app.services.representative_shares import Share
from app.services.user_errors import domain_error_text
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)
router = Router(name="sub_representatives_bot")

NO_ACCESS = "مدیریت زیرمجموعه برای این حساب فعال نیست"
FAILED = "انجام نشد؛ چند لحظه بعد دوباره تلاش کنید"
EMPTY = "هنوز زیرمجموعه‌ای نساخته‌اید."
APPLYING = " پاسارگارد هنوز تأیید نکرده و خودکار تکرار می‌شود."
PAGE_SIZE = 10

# What a tap needs confirmed first: the question and the label of the «yes» button.
CONFIRMATIONS = {
    "back": ("حجم و کاربری که این زیرمجموعه نفروخته و مصرف نکرده به پلن شما برگردد؟ سرویس مشتریانش تغییر نمی‌کند.",
             "↩️ پس گرفتن حجم"),
    "login": ("رمز فعلی این زیرمجموعه از کار می‌افتد و رمز تازه همین‌جا نشان داده می‌شود.", "🔑 ساخت رمز تازه"),
    # Its effect depends on the sub-representative (``ChildCard.turn_off_effect``).
    "off": (None, "⛔ غیرفعال کردن"),
    "share": (None, "📦 ادامه و تعیین حجم"),
}


def _button(text: str, action: str, principal_id: int) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=f"{CHILD_PREFIX}:{action}:{int(principal_id)}")


def _volume(card: desk.ChildCard) -> str:
    return f"{format_number(card.share.gb)} گیگ" if card.share.gb else "بدون حجم"


def _amount(share: Share) -> str:
    gb = f"{format_number(share.gb)} گیگ" if share.gb else "حجم نامحدود"
    return f"{gb} · {format_number(share.users)} کاربر" if share.users else f"{gb} · کاربر نامحدود"


def package_lines(package: desk.OwnPackage | None) -> list[str]:
    """The representative's package, what it gave away and what is left for its own sales."""
    if package is None:
        return []
    total, given = package.total, package.passed_on
    lines = [
        f"کل پلن شما: <b>{_amount(total)}</b>",
        f"داده‌شده: <b>{format_number(given.gb)} گیگ · {format_number(given.users)} کاربر</b>",
    ]
    if total.gb:
        own_users = f" · {format_number(total.users - given.users)} کاربر" if total.users else ""
        lines.append(f"سقف خود شما: <b>{format_number(total.gb - given.gb)} گیگ{own_users}</b>")
    return [*lines, ""]


def list_text(
    page: Page[desk.ChildCard], *, creation: CreationState, package: desk.OwnPackage | None = None
) -> str:
    lines = ["👥 <b>زیرمجموعه‌های من</b>", "", *package_lines(package)]
    lines += [
        f"• <code>{html.escape(c.username)}</code> — {_volume(c)}، فروخته {format_number(c.sold_gb)} — {c.status[1]}"
        for c in page.items
    ] or [EMPTY]
    if creation.refusal:
        lines += ["", creation.refusal]
    elif creation.limit:
        lines += ["", f"تعداد: {format_number(creation.made)} از {format_number(creation.limit)}"]
    return "\n".join(lines) + page_line(page)


def list_markup(page: Page[desk.ChildCard], ui: dict[str, str], *, may_create: bool, waiting: int = 0) -> InlineKeyboardMarkup:
    rows = kb.pack_long_list([_button(c.username[:40], "view", c.principal_id) for c in page.items])
    if pager := pager_row(page, PANEL_CALLBACK):
        rows.append(pager)
    if may_create:
        rows.append([InlineKeyboardButton(text="➕ زیرمجموعهٔ تازه", callback_data=start_callback(CREATE_WIZARD))])
    rows.append([InlineKeyboardButton(text="📦 پلن‌های زیرمجموعه", callback_data=PACKAGES_CALLBACK)])
    requests = f"🤝 درخواست‌ها ({format_number(waiting)})" if waiting else "🤝 درخواست‌ها"
    rows.append([
        InlineKeyboardButton(text=requests, callback_data=REQUESTS_CALLBACK),
        InlineKeyboardButton(text="⚙️ تنظیمات زیرمجموعه", callback_data=SALES_CALLBACK),
    ])
    rows.append([kb.back_button(ui, back_callback_for("res_child_pricing"))])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def card_text(card: desk.ChildCard) -> str:
    users = f"{format_number(card.share.users)} نفر" if card.share.users else "نامحدود"
    lines = [
        f"👤 <b><code>{html.escape(card.username)}</code></b>",
        "",
        f"وضعیت: <b>{card.status[1]}</b>",
        f"حجم: <b>{_volume(card)}</b>",
        f"فروخته‌شده: <b>{format_number(card.sold_gb)} گیگ</b>",
        f"سقف کاربر: <b>{users}</b>",
        f"تلگرام: {'وصل است' if card.has_telegram else 'وصل نیست'}",
    ]
    if card.package_name:
        lines.append(f"پلن: <b>{html.escape(card.package_name)}</b>")
    if card.period_gb:
        lines.append(f"فقط برای این دوره: <b>{format_number(card.period_gb)} گیگ</b>")
    if card.ends_at:
        lines.append(f"پایان زمان: <b>{format_date(card.ends_at)}</b>")
    if card.earlier_note:
        lines += ["", f"ℹ️ {card.earlier_note}"]
    if card.refusal:
        lines += ["", f"⚠️ {html.escape(card.refusal)}"]
    return "\n".join(lines)


def card_markup(card: desk.ChildCard, *, may_hold: bool = False) -> InlineKeyboardMarkup:
    pid = card.principal_id
    rows = [[_button("📦 تغییر حجم و کاربر", "ask_share" if card.earlier_note else "share", pid)]]
    if card.in_family:
        rows.append([_button("🔄 تمدید", "renew", pid), _button("⏳ زمان", "end", pid)])
    rows.append([_button("🧩 گروه‌ها", "groups", pid), _button("🛡 دسترسی‌ها", "perms", pid)])
    if card.unsold_gb:
        rows.append([_button("↩️ پس گرفتن حجم نفروخته", "ask_back", pid)])
    if card.is_on:
        rows.append([_button("🔑 رمز تازه", "ask_login", pid), _button("🔗 لینک تلگرام", "link", pid)])
        rows.append([_button("⛔ غیرفعال کردن", "ask_off", pid)])
    else:
        rows.append([_button("✅ فعال کردن", "on", pid)])
    rows.append([_button("🗑 حذف زیرمجموعه", "remove", pid)])
    if may_hold:
        rows.append([shop_hold_button(card.shop_id)])
    rows.append([kb.back_button(None, PANEL_CALLBACK)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_list(
    message: Message, session: AsyncSession, state: FSMContext | None, staff: dict[str, Any], index: int = 0
) -> None:
    listing = await desk.children_page(session, staff, page=index + 1, size=PAGE_SIZE)
    pager = listing.pager
    page = Page(items=listing.cards, index=pager["page"] - 1, count=pager["pages"], total=pager["total"])
    creation = await desk.own_creation_state(session, staff)
    markup = list_markup(page, await get_all_settings(session), may_create=creation.refusal is None, waiting=await own_waiting_count(session, staff))
    text = list_text(page, creation=creation, package=await desk.own_package_of(session, staff))
    await present_nav_panel(message, text=text, inline=markup, state=state)


async def open_sub_representatives(
    message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext | None = None,
    *, is_reseller_bot: bool = False, reseller_owner_id: int | None = None, push: bool = True, index: int = 0,
) -> None:
    """Shop hub leaf (callback or reply navigation)."""
    _ = push
    staff = await child_staff(session, BotContext(db_user, is_reseller_bot, reseller_owner_id))
    if not staff_may_manage_children(staff):
        await message.answer(NO_ACCESS)
        return
    if state is not None:
        await state.clear()
    await _show_list(message, session, state, staff, index)


@router.callback_query(F.data.regexp(rf"^{PANEL_CALLBACK}({PAGE_SUFFIX}\d{{1,5}})?$"))
async def open_list_cb(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    await callback.answer()
    if callback.message is not None:
        await open_sub_representatives(
            callback.message, session, db_user, state,
            is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id, index=page_number(callback.data),
        )


async def _show_card(callback: CallbackQuery, session: AsyncSession, staff: dict, pid: int, note: str = "") -> None:
    card = await desk.child_card(session, await desk.managed_family(session, staff, pid))
    text = card_text(card) + (f"\n\n{note}" if note else "")
    await present_nav_panel(callback.message, text=text, inline=card_markup(card, may_hold=may_hold_shops(staff)))


def _back_to_card(pid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(None, f"{CHILD_PREFIX}:view:{pid}")]])


async def _take_back(callback: CallbackQuery, session: AsyncSession, staff: dict, pid: int) -> None:
    result = await desk.take_back(session, staff, pid)
    await _show_card(callback, session, staff, pid, "✅ حجم فروخته‌نشده برگشت." + ("" if result.applied else APPLYING))


async def _login(callback: CallbackQuery, session: AsyncSession, staff: dict, pid: int) -> None:
    username, password = await desk.new_login(session, staff, pid)
    text = await login_text(session, staff, pid, username, password)
    await present_nav_panel(callback.message, text=text, inline=_back_to_card(pid))


async def _link(callback: CallbackQuery, session: AsyncSession, staff: dict, pid: int) -> None:
    text = await telegram_text(session, staff, pid)
    await present_nav_panel(callback.message, text=text, inline=_back_to_card(pid))


async def _off(callback: CallbackQuery, session: AsyncSession, staff: dict, pid: int) -> None:
    later = await desk.switch_child(session, staff, pid, on=False)
    await _show_card(callback, session, staff, pid, later or "✅ غیرفعال شد و ورودش بسته شد.")


async def _on(callback: CallbackQuery, session: AsyncSession, staff: dict, pid: int) -> None:
    await desk.switch_child(session, staff, pid, on=True)
    await _show_card(callback, session, staff, pid, "✅ فعال شد. رمز قبلی ممکن است کار نکند؛ «رمز تازه» بسازید.")


async def _ask(callback: CallbackQuery, session: AsyncSession, staff: dict, pid: int, action: str) -> None:
    family = await desk.managed_family(session, staff, pid)
    question, yes = CONFIRMATIONS[action]
    if question is None:
        card = await desk.child_card(session, family)
        question = card.earlier_note if action == "share" else card.turn_off_effect
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [_button(yes, action, pid)], [kb.back_button(None, f"{CHILD_PREFIX}:view:{pid}")],
    ])
    text = f"👤 <code>{html.escape(family.child_admin)}</code>\n\n{question}"
    await present_nav_panel(callback.message, text=text, inline=markup)


# Actions that open a form; each form checks the sub-representative again when it is saved.
RENEW_WIZARD = renewal_wizard("kidren", child_manager, lambda _staff: PANEL_CALLBACK)
FORMS = {
    "share": SHARE_WIZARD, "groups": GROUPS_WIZARD, "end": END_WIZARD, "perms": PERMISSIONS_WIZARD, "remove": REMOVE_WIZARD,
    "renew": RENEW_WIZARD,
}
Action = Callable[[CallbackQuery, AsyncSession, dict, int], Awaitable[None]]
ACTIONS: dict[str, Action] = {
    "view": _show_card, "back": _take_back, "login": _login, "link": _link, "off": _off, "on": _on,
}


async def _run(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, staff: dict, action: str, pid: int
) -> None:
    if action in FORMS:
        await assert_form_opens(session, staff, action, pid)
        await start_wizard(callback, state, session, wizard=FORMS[action], actor=staff, initial={"principal_id": pid})
    elif action.startswith("ask_"):
        await _ask(callback, session, staff, pid, action.removeprefix("ask_"))
    else:
        await ACTIONS[action](callback, session, staff, pid)


@router.callback_query(F.data.regexp(rf"^{CHILD_PREFIX}:(view|share|renew|end|groups|perms|remove|link|on|(ask_)?(back|login|off)|ask_share):\d{{1,9}}$"))
async def child_action_cb(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    staff = await child_staff(session, BotContext(db_user, is_reseller_bot, reseller_owner_id))
    if not staff_may_manage_children(staff) or callback.message is None:
        await callback.answer(NO_ACCESS, show_alert=True)
        return
    _prefix, action, raw_id = (callback.data or "").split(":")
    try:
        await _run(callback, session, state, staff, action, int(raw_id))
    except (ValueError, PrincipalLifecycleError) as exc:
        await rollback_quiet(session)
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    except (SQLAlchemyError, OSError):
        logger.exception("sub-representative action %s failed", action)
        await rollback_quiet(session)
        await callback.answer(FAILED, show_alert=True)
        return
    await callback.answer()
