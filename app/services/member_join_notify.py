"""Tell staff that a new person started the bot («عضو جدید»), once per person.

Off by default (``notify_new_member``). A person of a reseller shop is announced to that shop's
staff through its own bot, a platform customer to the platform admins; ``_dispatch_dual_notify``
keeps that isolation. The notice is claimed with an atomic update of
``bot_users.join_notified_at`` before anything is sent, so two updates of the same person never
announce them twice; existing users were marked by the migration.

A person who enters only after an admin's approval is not announced here: the staff already get
the entry request card about them (``entry_approval_notify``), and one message is enough.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Role
from app.services.db_safe import rollback_quiet
from app.services.entry_approval import is_request_expected, shop_key_of
from app.services.entry_approval_config import NOTIFY_KEY as ENTRY_REQUEST_KEY
from app.services.jalali_date import format_jalali
from app.services.notifications import _buyer_rows, _dispatch_dual_notify, customer_markup, notify_enabled
from app.services.numbers import to_fa_digits
from app.services.staff_notice_card import NoticeCard, NoticeRow

logger = logging.getLogger(__name__)

NOTIFY_KEY = "notify_new_member"
TITLE = "🙋 عضو جدید"
NO_PHONE = "ارسال نشده"


def new_member_card(user: BotUser, *, joined_at: datetime, phone: str | None = None) -> NoticeCard:
    """Name, username, Telegram id, phone (when the person shared it) and when they joined."""
    phone_row = (
        NoticeRow("📱", "شماره", phone[:32], code=True, ltr=True) if phone else NoticeRow("📱", "شماره", NO_PHONE)
    )
    return NoticeCard(TITLE, [
        *_buyer_rows(user),
        phone_row,
        NoticeRow("🗓", "زمان عضویت", to_fa_digits(format_jalali(joined_at, with_time=True))),
    ])


async def claim_join_notice(session: AsyncSession, user_id: int) -> bool:
    """True for the one caller that may announce this person; the claim is committed first."""
    try:
        result = await session.execute(
            update(BotUser)
            .where(BotUser.id == int(user_id), BotUser.join_notified_at.is_(None))
            .values(join_notified_at=datetime.now(timezone.utc))
        )
        await session.commit()
    except SQLAlchemyError:
        await rollback_quiet(session)
        logger.warning("join notice claim failed user=%s", user_id, exc_info=True)
        return False
    return result.rowcount == 1


async def _is_told_by_entry_request(session: AsyncSession, user: BotUser) -> bool:
    """True when the entry request card tells the same staff about this person."""
    if not await is_request_expected(session, user, shop_key=shop_key_of(user.reseller_id)):
        return False
    return await notify_enabled(session, ENTRY_REQUEST_KEY, reseller_id=user.reseller_id)


async def announce_new_member(bot: Bot, session: AsyncSession, user: BotUser) -> int:
    """Announce a person who was not announced yet; returns the chats reached (0 when off or done).

    Best effort: the person's /start never fails because staff could not be told.
    """
    if user.join_notified_at is not None or user.role != Role.USER.value:
        return 0
    if await _is_told_by_entry_request(session, user):
        # Not claimed: if no request reaches the staff, a later update still announces the person.
        return 0
    if not await claim_join_notice(session, int(user.id)):
        return 0
    joined_at = user.created_at or datetime.now(timezone.utc)
    card = new_member_card(user, joined_at=joined_at)
    markup = customer_markup(user_id=int(user.id), service_id=None, shop_id=user.reseller_id)
    try:
        return await _dispatch_dual_notify(
            bot, session, NOTIFY_KEY, card.text(), markup=markup, rich=card.rich(),
            ticket_reseller_id=user.reseller_id,
        )
    except (TelegramAPIError, OSError, TimeoutError):
        logger.warning("new member notice failed user=%s", user.id, exc_info=True)
        return 0
