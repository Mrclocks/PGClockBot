"""«پروکسی تلگرام» of a service from «⚙️ بیشتر»: one button per proxy the panel offers."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser, UserService
from app.services import bot_feedback_texts as feedback
from app.services.formatting import format_message
from app.services.numbers import to_fa_digits
from app.services.service_link_repair import refresh_saved_link
from app.services.service_scope import customer_may_use_service
from app.services.telegram_proxy import service_telegram_proxies
from app.services.users import current_shop_reseller_id, get_all_settings

router = Router(name="service_telegram_proxy")

TITLE = "✈️ پروکسی تلگرام"
TEXT = (
    "دکمهٔ زیر را بزنید و در تلگرام «اتصال» را انتخاب کنید.\n\n"
    "این پروکسی فقط برای خود تلگرام است و مخصوص شماست؛ برای بقیهٔ برنامه‌ها از لینک اشتراک استفاده کنید."
)
NO_PROXY = "الان پروکسی تلگرام برای این سرویس در دسترس نیست"


def _proxy_rows(links: tuple[str, ...]) -> list[list[InlineKeyboardButton]]:
    if len(links) == 1:
        return [[InlineKeyboardButton(text="✈️ اتصال به پروکسی", url=links[0])]]
    return [
        [InlineKeyboardButton(text=f"✈️ پروکسی {to_fa_digits(number)}", url=link)]
        for number, link in enumerate(links, start=1)
    ]


@router.callback_query(F.data.regexp(r"^svc:tgp:\d{1,10}$"))
async def show_telegram_proxies(callback: CallbackQuery, session: AsyncSession, db_user: BotUser) -> None:
    service_id = int((callback.data or "").rsplit(":", 1)[-1])
    service = await session.get(UserService, service_id)
    if not await customer_may_use_service(session, service, db_user.id, current_shop_reseller_id()):
        await callback.answer(feedback.NOT_FOUND, show_alert=True)
        return
    await refresh_saved_link(session, service)
    links = await service_telegram_proxies(service.subscription_url)
    if not links:
        await callback.answer(NO_PROXY, show_alert=True)
        return
    await callback.answer()
    ui = await get_all_settings(session)
    rows = [*_proxy_rows(links), [kb.back_button(ui, f"svc:more:{service_id}")]]
    if callback.message:
        await safe_edit_text(
            callback.message, format_message(TITLE, TEXT), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
        )
