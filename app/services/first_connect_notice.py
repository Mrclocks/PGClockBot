"""One congratulations when a purchased service connects for the first time.

The moment a customer's new config actually connects is when they need their service card.
A periodic check reads the panel for purchased services that have not been congratulated yet;
the first answer that shows a connection claims the service (stamped before anything is sent)
and the customer gets one message with the «مشاهده سرویس» button. Wording and button are the
editable bot texts of the «اولین اتصال» group; the switch is per shop. Newest candidates are
read first, so a service bought today is checked within one run even when older ones wait.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import InlineKeyboardMarkup
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, UserService
from app.services.bot_text_render import button, text_html
from app.services.panel_user_batch import panel_infos
from app.services.panel_values import panel_time
from app.services.service_preferences import service_label
from app.services.users import get_all_settings, on

logger = logging.getLogger(__name__)

# How often the scheduler runs the check (app/jobs/scheduler.py).
CHECK_INTERVAL_MINUTES = 15
BATCH_SIZE = 100
MAX_BATCHES = 5
SETTING_KEY = "first_connect_notice_enabled"
VIEW_CALLBACK = "svc:view:{service_id}"


def is_connected(info: dict[str, Any]) -> bool:
    """True when the panel shows the service has ever been online or carried traffic."""
    if panel_time(info.get("online_at")) is not None:
        return True
    try:
        return float(info.get("used_traffic") or 0) > 0
    except (TypeError, ValueError):
        return False


def notice_text_html(ui: dict[str, str], service: UserService) -> str:
    """The escaped greeting with the name the customer knows the service by."""
    return text_html(ui, "first_connect_notice", service_name=service_label(service))


def notice_markup(ui: dict[str, str], service_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[button(ui, "first_connect_btn_view", callback_data=VIEW_CALLBACK.format(service_id=service_id))]]
    )


async def _candidates(session: AsyncSession, before_id: int | None) -> list[UserService]:
    """The newest un-notified purchased services; ``before_id`` continues the slice of a run."""
    filters: list[Any] = [
        UserService.first_connect_notified_at.is_(None),
        UserService.pg_user_id.is_not(None),
        UserService.subscription_token.is_not(None),
        UserService.remark.like("order:%"),
        UserService.is_cancelled.is_(False),
        UserService.cancellation_pending.is_(False),
        UserService.shop_needs_review.is_(False),
        # A panel user the panel confirms as gone can never connect; the presence scan can clear it.
        UserService.panel_missing_at.is_(None),
    ]
    if before_id is not None:
        filters.append(UserService.id < before_id)
    return list(
        await session.scalars(
            select(UserService).where(*filters).order_by(UserService.id.desc()).limit(BATCH_SIZE)
        )
    )


async def _stamp(session: AsyncSession, service_id: int, now: datetime) -> bool:
    """Claim the service for this run; False when another run already stamped it."""
    claim = await session.execute(
        update(UserService)
        .where(UserService.id == service_id, UserService.first_connect_notified_at.is_(None))
        .values(first_connect_notified_at=now)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return claim.rowcount == 1


async def _eligible(
    session: AsyncSession, services: list[UserService], send_bot_for: Callable[[int | None], Bot | None]
) -> list[tuple[UserService, BotUser, Bot, dict[str, str]]]:
    owners = {
        int(user.id): user
        for user in await session.scalars(select(BotUser).where(BotUser.id.in_({service.bot_user_id for service in services})))
    }
    ui_by_shop: dict[int | None, dict[str, str]] = {}
    result = []
    for service in services:
        shop = int(service.shop_id) if service.shop_id else None
        if shop not in ui_by_shop:
            # Switch and texts are shop-scoped settings; get_all_settings caches per shop.
            ui_by_shop[shop] = await get_all_settings(session, reseller_id=shop)
        ui = ui_by_shop[shop]
        user, bot = owners.get(int(service.bot_user_id)), send_bot_for(shop)
        if on(ui.get(SETTING_KEY, "0")) and user is not None and not user.is_blocked and bot is not None:
            result.append((service, user, bot, ui))
    return result


async def _send(bot: Bot, user: BotUser, ui: dict[str, str], service: UserService) -> bool:
    try:
        await bot.send_message(
            user.telegram_id,
            notice_text_html(ui, service),
            parse_mode="HTML",
            reply_markup=notice_markup(ui, int(service.id)),
        )
    except (TelegramForbiddenError, TelegramBadRequest):
        return False
    except Exception:
        # The service is already stamped, so an unknown outcome is not retried.
        logger.warning("first-connect notice not confirmed for service %s", service.id, exc_info=True)
        return False
    return True


async def run_first_connect_check(
    session: AsyncSession, pg, send_bot_for: Callable[[int | None], Bot | None], *, now: datetime | None = None
) -> int:
    """Check one bounded slice of un-notified services and greet customers whose service just connected."""
    now = now or datetime.now(timezone.utc)
    sent = 0
    before_id: int | None = None
    for _ in range(MAX_BATCHES):
        services = await _candidates(session, before_id)
        if not services:
            break
        before_id = int(services[-1].id)
        eligible = await _eligible(session, services, send_bot_for)
        # No connection waits idle in a transaction on the panel (sessions do not expire on commit).
        await session.commit()
        infos = await panel_infos(pg, [service for service, _, _, _ in eligible])
        for (service, user, bot, ui), info in zip(eligible, infos, strict=True):
            if not info or info.get("error") or not is_connected(info):
                # Not connected (or unreadable) yet: the service stays un-notified for the next runs.
                continue
            if not await _stamp(session, int(service.id), now):
                continue
            if await _send(bot, user, ui, service):
                sent += 1
        if len(services) < BATCH_SIZE:
            break
    return sent
