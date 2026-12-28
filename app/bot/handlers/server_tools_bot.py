"""«🛠 سلامت و نگهداری سرور» in the owner bot: the system health lines and the safe maintenance tools.

The same checks as the web «سلامت سیستم» page (``collect_health``, read only) and the same
tools as «نگهداری سرور» (``maintenance``): reconnect the shop bots, clear the caches, re-sync
services from PasarGuard and restart the panel, each behind a confirmation and written to the
staff report. Each tool refuses to start while it is already running, so a repeated tap is
answered with that reason. Installation repair and lite mode stay on the web page.
Owner only (behind the owner gate). Callback data: ``srv:<view>``.
"""

from __future__ import annotations

import html
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.feature_staff import resolve_feature_staff
from app.bot.settings_groups import back_from_door
from app.bot.tg_utils import safe_edit_text
from app.bot.upkeep_entries import SERVER_TOOLS_CALLBACK
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services.maintenance import (
    clear_caches,
    record_maintenance,
    request_panel_restart,
    start_shop_bot_reconnect,
)
from app.services.numbers import to_fa_digits
from app.services.service_resync import start_resync
from app.services.shop_scope import is_platform_admin
from app.services.system_health import ERR, NEUTRAL, OK, WARN, HealthGroup, collect_health
from app.services.user_errors import domain_error_text

router = Router(name="server_tools_bot")

ROOT = "srv"
TITLE = "🛠 سلامت و نگهداری سرور"
TONE_ICONS = {OK: "🟢", WARN: "🟡", ERR: "🔴", NEUTRAL: "⚪️"}
# resolve_feature_staff gives the platform owner whatever the key; a shop never gets these tools.
OWNER_KEY = "maintenance"


@dataclass(frozen=True, slots=True)
class Tool:
    label: str
    confirm: str
    report: str
    run: Callable[[], Awaitable[str]]


async def _reconnect() -> str:
    start_shop_bot_reconnect()
    return "اتصال دوبارهٔ ربات‌ها شروع شد؛ چند ثانیهٔ دیگر وضعیت را تازه کنید"


async def _clear() -> str:
    return f"کش‌های پنل پاک شد ({to_fa_digits(clear_caches())} مورد)"


async def _resync() -> str:
    start_resync()
    return "همگام‌سازی با پاسارگارد شروع شد؛ چند لحظهٔ دیگر وضعیت را تازه کنید"


async def _restart() -> str:
    await request_panel_restart()
    return "پنل و ربات تا چند ثانیهٔ دیگر دوباره راه‌اندازی می‌شوند"


TOOLS: dict[str, Tool] = {
    "b": Tool("🔄 اتصال دوبارهٔ ربات فروشگاه‌ها", "ربات همهٔ فروشگاه‌های فعال یکی‌یکی دوباره وصل می‌شوند.",
              "اتصال دوبارهٔ ربات فروشگاه‌ها", _reconnect),
    "c": Tool("🧹 پاک کردن کش‌ها", "تنظیمات، منو، ظاهر و داده‌های موقت پاسارگارد دوباره خوانده می‌شوند.",
              "پاک کردن کش‌های پنل", _clear),
    "s": Tool("🔁 همگام‌سازی با پاسارگارد", "وضعیت همهٔ سرویس‌ها از پاسارگارد دوباره خوانده می‌شود.",
              "همگام‌سازی سرویس‌ها با پنل", _resync),
    "r": Tool("♻️ راه‌اندازی مجدد پنل", "پنل و ربات چند ثانیه از دسترس خارج می‌شوند و دوباره بالا می‌آیند.",
              "درخواست راه‌اندازی مجدد پنل", _restart),
}


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


def home_view(groups: tuple[HealthGroup, ...]) -> tuple[str, InlineKeyboardMarkup]:
    lines = [f"<b>{TITLE}</b>"]
    for group in groups:
        lines += ["", f"<b>{html.escape(group.label)}</b>"]
        lines += [
            f"{TONE_ICONS.get(item.tone, '⚪️')} {html.escape(item.label)}: {html.escape(item.summary)}"
            for item in group.items
        ]
    rows = [[_button(tool.label, f"{ROOT}:{code}")] for code, tool in TOOLS.items()]
    rows.append([_button("🔄 تازه‌سازی", SERVER_TOOLS_CALLBACK)])
    rows.append([kb.back_button(None, back_from_door(SERVER_TOOLS_CALLBACK))])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_view(code: str) -> tuple[str, InlineKeyboardMarkup]:
    tool = TOOLS[code]
    rows = [[_button(f"✅ بله، {tool.label}", f"{ROOT}:{code.upper()}")], [kb.back_button(None, SERVER_TOOLS_CALLBACK)]]
    return f"⚠️ <b>{html.escape(tool.label)}</b>\n{html.escape(tool.confirm)}", InlineKeyboardMarkup(inline_keyboard=rows)


async def run_tool(session: AsyncSession, staff: dict, code: str) -> str:
    """Run one tool and record it; ``ValueError`` with the reason when it cannot start now."""
    tool = TOOLS[code]
    if code == "r":
        # Recorded first: the process answering this tap is about to stop.
        await record_maintenance(session, staff, label=tool.report)
        return await tool.run()
    done = await tool.run()
    await record_maintenance(session, staff, label=tool.report)
    return done


@router.callback_query(F.data.startswith(f"{ROOT}:"))
async def server_tools_callback(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, is_reseller_bot: bool = False,
) -> None:
    staff = await resolve_feature_staff(session, db_user, OWNER_KEY, is_reseller_bot=is_reseller_bot)
    if staff is None or not is_platform_admin(staff):
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    view = (callback.data or "").split(":", 1)[1]
    if view in TOOLS:
        await callback.answer()
        text, markup = confirm_view(view)
    elif view.lower() in TOOLS and view.isupper():
        try:
            done = await run_tool(session, staff, view.lower())
        except ValueError as exc:
            await callback.answer(domain_error_text(exc), show_alert=True)
            return
        await callback.answer(done, show_alert=True)
        text, markup = home_view(await collect_health(session))
    elif view == "h":
        await callback.answer()
        text, markup = home_view(await collect_health(session))
    else:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    if callback.message:
        await safe_edit_text(callback.message, text, reply_markup=markup)
