"""Tell the admins who can decide that a customer asked to add an existing service."""

from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import BotUser
from app.services.notifications import _buyer_rows, _dispatch_dual_notify
from app.services.staff_notice_card import NoticeCard, NoticeRow

logger = logging.getLogger(__name__)

NOTIFY_KEY = "notify_service_import_request"
REVIEW_PATH = "/settings?tab=service_import"
REVIEW_BUTTON = "بررسی درخواست‌ها"
REVIEW_HINT = "تأیید یا رد در تب «افزودن سرویس قبلی» تنظیمات انجام می‌شود."


def _review_markup(*, shop: bool) -> InlineKeyboardMarkup | None:
    base = get_settings().public_base_url.rstrip("/")
    if not base.startswith("https://"):
        return None
    path = REVIEW_PATH.replace("/settings", "/shop-settings", 1) if shop else REVIEW_PATH
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=REVIEW_BUTTON, url=base + path)]])


def service_import_card(*, user: BotUser, panel_username: str, request_id: int) -> NoticeCard:
    """The request number, the customer and the panel username they asked to add (copyable)."""
    return NoticeCard(
        "➕ درخواست افزودن سرویس قبلی",
        [
            NoticeRow("🔢", "درخواست", f"#{int(request_id)}"),
            *_buyer_rows(user),
            NoticeRow("🧾", "کاربر پنل", panel_username or "—", code=bool(panel_username), ltr=True),
        ],
        notes=[REVIEW_HINT],
    )


async def notify_service_import_request(
    bot: Bot, session: AsyncSession, *, user: BotUser, panel_username: str, request_id: int, shop_id: int | None
) -> int:
    """Notify the shop the request was made in (or the platform admins); returns how many chats got it.

    Best effort: the request is already stored and shows in the settings tab, so a Telegram
    failure never fails the customer's flow.
    """
    card = service_import_card(user=user, panel_username=panel_username, request_id=request_id)
    try:
        return await _dispatch_dual_notify(
            bot, session, NOTIFY_KEY, card.text(), rich=card.rich(),
            markup=_review_markup(shop=bool(shop_id)),
            ticket_user_id=int(user.id), ticket_reseller_id=int(shop_id) if shop_id else None,
        )
    except (TelegramAPIError, OSError, TimeoutError):
        logger.warning("service import request notice failed request=%s", request_id, exc_info=True)
        return 0
