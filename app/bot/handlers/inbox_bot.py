"""«📥 مرکز اقدام» in the bots: the same rows as the web action center, each with a way to act or to hide it.

The rows, their order and what is hidden come from the web's own builders, so both sides always agree; hiding a row
here hides it on the web too. The shop comes from the bot the update arrived on.

Callback data: ``inb:l`` the list, ``inb:h:<alert key>`` hide one row for a day.
"""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.admin_menu_entries import REPORTS_HUB_CALLBACK, RESELLERS_HUB_CALLBACK, TICKETS
from app.bot.feature_staff import resolve_feature_staff
from app.bot.handlers import queue_lists
from app.bot.handlers.stuck_orders import LIST_CALLBACK as DELIVERY_CALLBACK
from app.bot.hub_entries import SERVICE_SHOP_REVIEW_CALLBACK
from app.bot.inbox_entries import INBOX_CALLBACK, INBOX_ROOT
from app.bot.nav_inline import with_inline_back
from app.bot.panel_ticket_entries import PANEL_TICKETS_CALLBACK
from app.bot.payg_review_entries import PAYG_REVIEW_CALLBACK
from app.bot.reseller_hub_groups import back_callback_for
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.inbox_dismissals import MODE_24H, alert_counts, upsert_dismissal
from app.services.inbox_entries import TONE_ERR, InboxEntry, inbox_entries
from app.services.panel_inbox import build_inbox_context, invalidate_inbox_sidebar_cache
from app.services.shop_scope import is_platform_admin, shop_owner_id
from app.services.user_errors import domain_error_text
from app.services.users import get_all_settings

router = Router(name="inbox_bot")

PERMISSION = "dashboard"
OWNER_SCREENS = {
    "ticket_alert": PANEL_TICKETS_CALLBACK,
    "payg_suspended": RESELLERS_HUB_CALLBACK,
    "payg_low": RESELLERS_HUB_CALLBACK,
    "ac:pending": "adm:payments",
    "ac:delivery": DELIVERY_CALLBACK,
    "ac:tickets": TICKETS.callback,
    "ac:shop_review": SERVICE_SHOP_REVIEW_CALLBACK,
}
# A row that cannot be hidden has no key; its web address names it.
OWNER_SCREENS_BY_HREF = {"/payg/charges/review": PAYG_REVIEW_CALLBACK}
HIDEABLE = r"[a-z_]{1,24}(?::[a-z_]{1,24})?"


def _screen_for(entry: InboxEntry, *, shop_id: int | None) -> str | None:
    """The bot screen where this row is handled; None when only the web has one."""
    if shop_id is None:
        return OWNER_SCREENS.get(entry.dismiss_key) or OWNER_SCREENS_BY_HREF.get(entry.href)
    scope = queue_lists.shop_scope(shop_id)
    return {
        "ticket_alert": PANEL_TICKETS_CALLBACK,
        "ac:pending": queue_lists.list_callback(scope, queue_lists.RECEIPTS),
        "ac:tickets": queue_lists.list_callback(scope, queue_lists.TICKETS),
    }.get(entry.dismiss_key)


async def _show(callback: CallbackQuery, session: AsyncSession, staff: dict, ctx: dict) -> None:
    shop_id = None if is_platform_admin(staff) else shop_owner_id(staff)
    entries = inbox_entries(ctx)
    lines = ["<b>📥 مرکز اقدام</b>"]
    rows: list[list[InlineKeyboardButton]] = []
    for entry in entries:
        mark = "🔴" if entry.tone == TONE_ERR else "🔸"
        lines.append(f"{mark} <b>{html.escape(entry.title)}</b>\n{html.escape(entry.detail)}")
        screen = _screen_for(entry, shop_id=shop_id)
        row = [InlineKeyboardButton(text=f"↗️ {entry.title}"[:64], callback_data=screen)] if screen else []
        if entry.dismiss_key and entry.dismiss_key != "ac:shop_review":
            label = "🙈 یک روز پنهان" if screen else f"🙈 یک روز پنهان: {entry.title}"
            row.append(InlineKeyboardButton(text=label[:64], callback_data=f"{INBOX_ROOT}:h:{entry.dismiss_key}"))
        rows += [row] if row else []
    if not entries:
        lines.append("کاری در انتظار شما نیست. ✅")
    if not ctx.get("action_center_ok", True):
        lines.append("⚠️ صف سفارش‌ها و تیکت‌ها خوانده نشد؛ کمی بعد دوباره باز کنید.")
    back = REPORTS_HUB_CALLBACK if shop_id is None else back_callback_for("res_dash")
    if callback.message:
        markup = with_inline_back(InlineKeyboardMarkup(inline_keyboard=rows), await get_all_settings(session), back)
        await safe_edit_text(callback.message, "\n\n".join(lines), reply_markup=markup)


@router.callback_query(F.data.regexp(rf"^(?:{INBOX_CALLBACK}|{INBOX_ROOT}:h:{HIDEABLE})$"))
async def action_center(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    staff = await resolve_feature_staff(
        session, db_user, PERMISSION, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if not staff:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    ctx = await build_inbox_context(session, None, staff)
    hidden_key = callback.data.partition(f"{INBOX_ROOT}:h:")[2]
    entry = next((row for row in inbox_entries(ctx) if hidden_key and row.dismiss_key == hidden_key), None)
    if entry is not None:
        try:
            await upsert_dismissal(
                session, staff=staff, alert_key=hidden_key, mode=MODE_24H, entity_id=entry.entity_id,
                seen_count=alert_counts(ctx).get(hidden_key, 0),
            )
        except ValueError as exc:
            await callback.answer(domain_error_text(exc), show_alert=True)
            return
        invalidate_inbox_sidebar_cache(staff)
        ctx = await build_inbox_context(session, None, staff)
    await callback.answer("یک روز پنهان شد" if entry else None)
    await _show(callback, session, staff, ctx)
