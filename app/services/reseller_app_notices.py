"""Staff notices for a reseller application: a new request, a paid request, and an activated agency.

Each notice is a :class:`NoticeCard`, sent as a rich message with copy buttons for the applicant's
username, Telegram id, requested shop name and panel username, or as its HTML text where Telegram
refuses rich messages.
"""

from __future__ import annotations

import html
import logging
from dataclasses import dataclass
from enum import Enum

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import BotUser, Order, ResellerApplication, ResellerApplicationStatus
from app.services.chat_records import keep_sent
from app.services.notifications import _amount_row, _buyer_rows, _reseller_app_detail_rows
from app.services.staff_notice_card import NoticeCard, NoticeRow, send_notice_card

logger = logging.getLogger(__name__)

AUTO_APPROVED_NOTE = "تأیید خودکار پس از پرداخت"
AWAITING_REVIEW_NOTE = "🕓 منتظر تأیید شما"
OUTCOME_UNKNOWN_NOTE = (
    "⏳ نتیجهٔ ساخت ادمین در پاسارگارد نامشخص است؛ پیش از تأیید دوباره، "
    "ادمین‌های پاسارگارد را بررسی کنید. تأیید دوباره پس از ۵ دقیقه ممکن است."
)


class ApplicationStage(Enum):
    NEW = "🤝 درخواست نمایندگی جدید"
    PAID = "🤝 درخواست نمایندگی پرداخت‌شده"
    APPROVED = "✅ نمایندگی فعال شد"


@dataclass(slots=True)
class ApplicationNotice:
    """What one notice is about; ``order`` is the fee checkout, absent for a free plan."""

    stage: ApplicationStage
    app_id: int
    user: BotUser | None
    order: Order | None = None
    error: str | None = None
    creds: dict | None = None


def application_id_of(order: Order) -> int | None:
    """The application a ``reseller_app:<id>`` order pays for."""
    note = (order.note or "").strip()
    if not note.startswith("reseller_app:"):
        return None
    raw_id = note.split(":", 1)[1]
    return int(raw_id) if raw_id.isdigit() else None


def _account_rows(creds: dict | None) -> list[NoticeRow]:
    """The new shop's logins (never its passwords), so staff can find it in the panel."""
    creds = creds or {}
    pg_username = str(creds.get("pg_username") or "").strip()
    web_username = str(creds.get("web_username") or "").strip()
    rows = []
    if pg_username:
        rows.append(NoticeRow("🛡", "ادمین پاسارگارد", pg_username, code=True, ltr=True))
    if web_username and web_username != pg_username:
        rows.append(NoticeRow("🌐", "نام کاربری وب‌پنل", web_username, code=True, ltr=True))
    return rows


def _notes(notice: ApplicationNotice, app: ResellerApplication | None) -> list[str]:
    if notice.stage is ApplicationStage.APPROVED:
        return [AUTO_APPROVED_NOTE] if notice.order is not None else []
    notes = []
    if notice.error:
        notes.append(f"⚠️ <b>فعال‌سازی خودکار انجام نشد:</b> {html.escape(notice.error)}")
    if app is not None and app.status == ResellerApplicationStatus.PROVISIONING.value:
        notes.append(OUTCOME_UNKNOWN_NOTE)
    else:
        notes.append(AWAITING_REVIEW_NOTE)
    return notes


async def application_notice_card(session: AsyncSession, notice: ApplicationNotice) -> NoticeCard:
    """The staff card: request and order numbers, the applicant, the amount, the plan and its terms."""
    rows = [NoticeRow("🔢", "درخواست", f"#{notice.app_id}")]
    if notice.order is not None:
        rows.append(NoticeRow("🧾", "سفارش", f"#{notice.order.id}"))
    rows += _buyer_rows(notice.user)
    if notice.order is not None:
        rows.append(_amount_row(int(notice.order.amount or 0), None))
    rows += await _reseller_app_detail_rows(session, f"reseller_app:{notice.app_id}")
    rows += _account_rows(notice.creds)
    app = await session.get(ResellerApplication, notice.app_id)
    return NoticeCard(notice.stage.value, rows, notes=_notes(notice, app))


async def send_to_platform_admins(bot: Bot, card: NoticeCard, *, markup: InlineKeyboardMarkup | None) -> int:
    """Send ``card`` to every platform admin; returns how many got it.

    Best effort: the application is already stored and listed in the panel, so a chat that
    blocked the bot or a Telegram error never fails the applicant's flow.
    """
    sent = 0
    for admin_id in get_settings().admin_ids:
        try:
            with keep_sent():  # a notice or review item, never a temporary panel
                await send_notice_card(bot, int(admin_id), card, markup=markup)
            sent += 1
        except (TelegramAPIError, OSError, TimeoutError):
            logger.warning("reseller application notice failed chat_id=%s", admin_id, exc_info=True)
    return sent
