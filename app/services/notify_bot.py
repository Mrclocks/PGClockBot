"""«ربات اعلان»: a second Telegram bot that delivers the platform admins' notices.

The owner connects it with a token from BotFather (checked with ``getMe``, stored sealed with
``secret_box``) and chooses, notice by notice, whether it comes from the main bot or from this one.
This bot only sends: it receives no updates, so a button that acts in the bot (approve, reply,
open a screen) would do nothing there. Only informational notices can be routed to it; they keep
their link buttons, and one with action buttons gets a link that reopens it, buttons and all, in the
main bot (``notify_bot_handoff``). An admin who never started the notification bot still gets the
notice from the main bot, so routing a notice never loses it.

Platform owner only: shop notices always come from the shop's own bot.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramUnauthorizedError
from aiogram.types import InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerProfile
from app.services.db_safe import rollback_quiet
from app.services.notify_bot_handoff import create_handoff, handoff_markup, has_tap_buttons
from app.services.replaceable_notices import clear_notices
from app.services.secret_box import hash_bot_token, reveal_bot_token, seal_bot_token
from app.services.users import get_all_settings, on, set_settings_bulk
from app.services.outbound_proxy import telegram_session

logger = logging.getLogger(__name__)

TOKEN_KEY = "notify_bot_token"
USERNAME_KEY = "notify_bot_username"
ROUTE_PREFIX = "nbot_"
PLATFORM = 0
TOKEN_RE = re.compile(r"^\d{5,12}:[A-Za-z0-9_-]{30,60}$")
TEST_TEXT = "🔔 پیام آزمایشی ربات اعلان — اعلان‌هایی که برای این ربات انتخاب کرده‌اید از اینجا می‌آیند."

# Notices that only inform: nothing in them needs a tap handled by the bot.
ROUTABLE_KEYS: tuple[str, ...] = (
    "notify_new_member",
    "notify_new_subscription",
    "notify_trial_claimed",
    "notify_wallet_topup",
    "notify_auto_approve",
    "notify_account_edits",
    "notify_service_cancellation",
    "notify_outage_report",
    "notify_panel_update",
    "notify_ssl_expiry",
    "notify_panel_delivery_failures",
    "notify_service_panel_missing",
)

INVALID_TOKEN = "توکن ربات اعلان معتبر نیست؛ آن را کامل از BotFather کپی کنید."
TOKEN_IN_USE = "این توکن متعلق به ربات اصلی یا ربات یک فروشگاه است؛ برای اعلان‌ها یک ربات تازه در BotFather بسازید."
TOKEN_REJECTED = "تلگرام این توکن را نپذیرفت؛ توکن را از BotFather دوباره کپی کنید."
TELEGRAM_UNREACHABLE = "اتصال به تلگرام برای بررسی توکن ممکن نشد؛ کمی بعد دوباره امتحان کنید."
NOT_CONNECTED = "ربات اعلان هنوز وصل نشده است."

SendToChats = Callable[[Bot, list[int], bool], Awaitable[int]]


class NotifyBotRefused(ValueError):
    """The owner's request was refused; the message is safe to show in the panel."""


@dataclass(frozen=True, slots=True)
class NotifyBotState:
    connected: bool
    username: str
    routes: dict[str, bool]


@dataclass(frozen=True, slots=True)
class TestResult:
    reached: list[int]
    missed: list[int]


def route_key(notify_key: str) -> str:
    return f"{ROUTE_PREFIX}{notify_key}"


def open_bot(token: str) -> Bot:
    return Bot(token=token, session=telegram_session(), default=DefaultBotProperties(parse_mode=ParseMode.HTML))


async def load_state(session: AsyncSession) -> NotifyBotState:
    ui = await get_all_settings(session, reseller_id=PLATFORM)
    connected = bool(reveal_bot_token(ui.get(TOKEN_KEY)))
    routes = {key: on(ui.get(route_key(key), "0")) for key in ROUTABLE_KEYS}
    return NotifyBotState(connected, (ui.get(USERNAME_KEY) or "") if connected else "", routes)


def clean_token(raw: str) -> str:
    token = (raw or "").strip()
    if not TOKEN_RE.match(token):
        raise NotifyBotRefused(INVALID_TOKEN)
    return token


async def _token_in_use(session: AsyncSession, token: str, *, main_token: str) -> bool:
    if token == (main_token or "").strip():
        return True
    owner = await session.scalar(
        select(ResellerProfile.id).where(ResellerProfile.bot_token_hash == hash_bot_token(token)).limit(1)
    )
    return owner is not None


async def bot_username(token: str, *, opener: Callable[[str], Bot] = open_bot) -> str:
    """The bot's @username from ``getMe``; refuses a token Telegram rejects."""
    bot = opener(token)
    try:
        me = await bot.get_me()
    except TelegramUnauthorizedError:
        raise NotifyBotRefused(TOKEN_REJECTED) from None
    except (TelegramAPIError, OSError, TimeoutError):
        logger.warning("notify bot getMe failed", exc_info=True)
        raise NotifyBotRefused(TELEGRAM_UNREACHABLE) from None
    finally:
        await bot.session.close()
    return (me.username or "").strip()


async def connect(
    session: AsyncSession, raw_token: str, *, main_token: str, opener: Callable[[str], Bot] = open_bot
) -> str:
    """Check and store the notification bot's token; returns its @username."""
    token = clean_token(raw_token)
    if await _token_in_use(session, token, main_token=main_token):
        raise NotifyBotRefused(TOKEN_IN_USE)
    await session.commit()  # no transaction stays open across the Telegram call
    username = await bot_username(token, opener=opener)
    await set_settings_bulk(
        session, {TOKEN_KEY: seal_bot_token(token) or "", USERNAME_KEY: username}, reseller_id=PLATFORM
    )
    return username


async def disconnect(session: AsyncSession) -> None:
    """Forget the token; every notice comes from the main bot again (the choices are kept)."""
    await set_settings_bulk(session, {TOKEN_KEY: "", USERNAME_KEY: ""}, reseller_id=PLATFORM)


async def save_routes(session: AsyncSession, form: dict[str, object]) -> None:
    on_values = {"1", "on", "true", True}
    payload = {route_key(key): "1" if form.get(route_key(key)) in on_values else "0" for key in ROUTABLE_KEYS}
    await set_settings_bulk(session, payload, reseller_id=PLATFORM)


async def open_notify_bot(session: AsyncSession) -> Bot | None:
    """A bot for the stored token (the caller closes its session), or None when none is connected."""
    ui = await get_all_settings(session, reseller_id=PLATFORM)
    token = (reveal_bot_token(ui.get(TOKEN_KEY)) or "").strip()
    return open_bot(token) if token else None


def link_buttons_only(markup: InlineKeyboardMarkup | None) -> InlineKeyboardMarkup | None:
    """The link buttons of ``markup``; buttons the notification bot could not handle are dropped."""
    if markup is None:
        return None
    rows = [[button for button in row if button.url] for row in markup.inline_keyboard]
    rows = [row for row in rows if row]
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def notify_bot_markup(
    session: AsyncSession, main_bot: Bot, markup: InlineKeyboardMarkup | None, *, text: str, recipients: list[int]
) -> InlineKeyboardMarkup | None:
    """The buttons a routed notice gets: its links, and a link that reopens it in the main bot when it had taps."""
    if not has_tap_buttons(markup):
        return link_buttons_only(markup)
    try:
        username = (await main_bot.me()).username
        if not username:
            return link_buttons_only(markup)
        token = await create_handoff(session, text=text, markup=markup, recipients=recipients)
    except (TelegramAPIError, OSError, TimeoutError, SQLAlchemyError):
        # The notice still goes out; only the way back to its buttons is missing.
        logger.warning("notify bot handoff not saved", exc_info=True)
        await rollback_quiet(session)
        return link_buttons_only(markup)
    return handoff_markup(markup, bot_username=username, token=token)


class NoticeButtons:
    """The buttons of one notice: as given for the main bot, worked out once for the notification bot."""

    def __init__(
        self, session: AsyncSession, main_bot: Bot, markup: InlineKeyboardMarkup | None, *, text: str,
        recipients: list[int],
    ) -> None:
        self._session, self._main_bot, self._markup = session, main_bot, markup
        self._text, self._recipients = text, recipients
        self._routed: list[InlineKeyboardMarkup | None] = []

    async def for_send(self, through_notify_bot: bool) -> InlineKeyboardMarkup | None:
        if not through_notify_bot:
            return self._markup
        if not self._routed:
            self._routed.append(await notify_bot_markup(
                self._session, self._main_bot, self._markup, text=self._text, recipients=self._recipients
            ))
        return self._routed[0]


async def _routed(session: AsyncSession, notify_key: str) -> bool:
    if notify_key not in ROUTABLE_KEYS:
        return False
    ui = await get_all_settings(session, reseller_id=PLATFORM)
    return on(ui.get(route_key(notify_key), "0"))


async def deliver_platform_notice(
    session: AsyncSession, notify_key: str, main_bot: Bot, chat_ids: list[int], send: SendToChats
) -> int:
    """Send to the platform admins from the bot chosen for ``notify_key``; returns chats reached.

    ``send(bot, chats, link_only)`` sends the notice. Through the notification bot each admin is
    tried on their own, and one it cannot reach (never started it, blocked it) gets the main bot.
    """
    if not chat_ids or not await _routed(session, notify_key):
        return await send(main_bot, chat_ids, False)
    notify_bot = await open_notify_bot(session)
    if notify_bot is None:
        return await send(main_bot, chat_ids, False)
    reached = 0
    try:
        for chat_id in chat_ids:
            if await send(notify_bot, [chat_id], True):
                reached += 1
            else:
                reached += await send(main_bot, [chat_id], False)
    finally:
        await notify_bot.session.close()
    return reached


async def clear_routed_notices(session: AsyncSession, replace_key: str) -> None:
    """Remove a cleared alert the notification bot sent (the main bot clears its own)."""
    notify_bot = await open_notify_bot(session)
    if notify_bot is None:
        return
    try:
        await clear_notices(session, notify_bot, replace_key)
    finally:
        await notify_bot.session.close()


async def send_test(session: AsyncSession, chat_ids: list[int]) -> TestResult:
    """A test message to each admin; ``missed`` are admins who must start the notification bot."""
    notify_bot = await open_notify_bot(session)
    if notify_bot is None:
        raise NotifyBotRefused(NOT_CONNECTED)
    reached: list[int] = []
    missed: list[int] = []
    try:
        for chat_id in chat_ids:
            try:
                await notify_bot.send_message(int(chat_id), TEST_TEXT)
                reached.append(int(chat_id))
            except (TelegramAPIError, OSError, TimeoutError):
                logger.info("notify bot test not delivered chat=%s", chat_id, exc_info=True)
                missed.append(int(chat_id))
    finally:
        await notify_bot.session.close()
    return TestResult(reached, missed)
