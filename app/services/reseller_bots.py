"""Runtime manager for reseller-owned Telegram bots: polling by default, webhook when configured."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from sqlalchemy import select

from app.db.models import ResellerProfile
from app.services.bot_polling import poll_updates
from app.services.bot_updates import BotUpdateScheduler, get_update_scheduler
from app.services.secret_box import hash_bot_token, reveal_bot_token
from app.db.session import SessionLocal
from app.services.outbound_proxy import telegram_session

if TYPE_CHECKING:
    from app.services.shop_bot_webhook import ShopWebhookConfig

log = logging.getLogger(__name__)

# Registering or removing a webhook must not hold up starting or stopping the other shops.
WEBHOOK_SETUP_SECONDS = 25
# Shop bots connecting to Telegram at the same time when the service starts.
START_CONCURRENCY = 5
START_RETRY_FIRST_SEC = 15.0
START_RETRY_MAX_SEC = 900.0

_manager: "ResellerBotManager | None" = None
_TOKEN_LOOKUP_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}
_TOKEN_LOOKUP_TTL = 60.0


class ResellerBotManager:
    """Polls each reseller bot and hands its updates to the shared update scheduler.

    Updates are not handled inline: one slow update would hold up every other customer of the shop.
    The scheduler runs customers in parallel and each customer's updates in order.
    """

    def __init__(
        self,
        dispatcher: Dispatcher,
        scheduler: BotUpdateScheduler | None = None,
        *,
        webhook: ShopWebhookConfig | None = None,
    ):
        self.dispatcher = dispatcher
        self._scheduler = scheduler or get_update_scheduler()
        self._webhook = webhook
        self._tasks: dict[int, asyncio.Task] = {}
        self._bots: dict[int, Bot] = {}
        # Shops whose updates arrive by webhook: no poll task, the shared route feeds the scheduler.
        self._webhook_ids: set[int] = set()
        self._locks: dict[int, asyncio.Lock] = {}
        # Stopped bots still letting their in-flight updates finish (see _stop_locked).
        self._stopping: set[asyncio.Task[None]] = set()

    def _lock_for(self, reseller_profile_id: int) -> asyncio.Lock:
        """One start or stop at a time per shop; a slow shop does not hold up the others."""
        return self._locks.setdefault(int(reseller_profile_id), asyncio.Lock())

    async def start_all(self) -> int:
        """Start every active shop bot that is not running, a few at a time; returns how many failed."""
        async with SessionLocal() as session:
            shops = [
                (int(row.id), row.bot_token, row.bot_telegram_id)
                for row in await session.execute(
                    select(ResellerProfile.id, ResellerProfile.bot_token, ResellerProfile.bot_telegram_id).where(
                        ResellerProfile.is_active.is_(True),
                        ResellerProfile.setup_completed_at.is_not(None),
                        ResellerProfile.bot_token.is_not(None),
                    ).order_by(ResellerProfile.id)
                )
                if row.bot_token and int(row.id) not in self._bots
            ]
        gate = asyncio.Semaphore(START_CONCURRENCY)

        async def start(profile_id: int, sealed_token: str, telegram_id: int | None) -> bool:
            async with gate:
                try:
                    return await self.start_reseller(
                        profile_id, reveal_bot_token(sealed_token), bot_telegram_id=telegram_id
                    )
                except Exception:  # noqa: BLE001 - one shop's bot must not stop the others from starting
                    log.exception("Failed to start reseller bot profile_id=%s", profile_id)
                    return False

        return (await asyncio.gather(*(start(*shop) for shop in shops))).count(False)

    async def keep_starting(self) -> None:
        """Start the shop bots and try the ones that failed again, at a growing distance, until all run."""
        delay = START_RETRY_FIRST_SEC
        while True:
            try:
                failed = await self.start_all()
            except Exception:  # noqa: BLE001 - the shop list could not be read; the next round reads it again
                log.exception("shop bots could not be listed")
                failed = 1
            if not failed:
                return
            log.warning("%s shop bot(s) not started; trying again in %ss", failed, int(delay))
            await asyncio.sleep(delay)
            delay = min(delay * 2, START_RETRY_MAX_SEC)

    async def start_reseller(
        self,
        reseller_profile_id: int,
        token: str,
        bot_telegram_id: int | None = None,
    ) -> bool:
        token = (token or "").strip()
        if not token:
            return False
        async with self._lock_for(reseller_profile_id):
            await self._stop_locked(reseller_profile_id)
            # app.bot imports this module; import here, like chat_menu below, to avoid a cycle.
            from app.bot.chat_screen import install_screen_rules
            from app.bot.dead_end_guard import install_dead_end_guard
            from app.bot.screen_replay import install_replay_guard

            bot = Bot(token=token, session=telegram_session(), default=DefaultBotProperties(parse_mode=ParseMode.HTML))
            bot = install_dead_end_guard(install_screen_rules(install_replay_guard(bot)))
            registered = False
            try:
                me = await asyncio.wait_for(bot.get_me(request_timeout=12), timeout=15)
                tg_id = int(me.id)
                uname = me.username or ""
                from app.bot.chat_menu import sync_telegram_menu_button

                # A shop bot's «Open» is its own Mini App, and only while the shop has it on.
                menu_url = await _shop_menu_url(reseller_profile_id)
                await asyncio.wait_for(
                    sync_telegram_menu_button(
                        bot, allow_miniapp=bool(menu_url), url=menu_url or None
                    ),
                    timeout=20,
                )

                async with SessionLocal() as session:
                    row = await session.get(ResellerProfile, reseller_profile_id)
                    if row:
                        row.bot_telegram_id = tg_id
                        row.bot_username = uname
                        await session.commit()
                        try:
                            setattr(
                                bot,
                                "_pgclock_reseller",
                                {
                                    "profile_id": int(reseller_profile_id),
                                    "user_id": int(row.user_id),
                                    "bot_telegram_id": tg_id,
                                    "bot_username": uname,
                                },
                            )
                        except Exception:
                            log.debug("start_reseller: ignored failure", exc_info=True)

                self._bots[reseller_profile_id] = bot
                registered = True
                await self._begin_delivery(reseller_profile_id, bot)
                log.info("Started reseller bot profile=%s (@%s)", reseller_profile_id, uname)
                return True
            except Exception as e:
                log.warning("reseller bot %s start failed: %s", reseller_profile_id, e)
                return False
            finally:
                if not registered:
                    try:
                        await bot.session.close()
                    except Exception:
                        log.debug("start_reseller: ignored failure", exc_info=True)

    async def _begin_delivery(self, reseller_profile_id: int, bot: Bot) -> None:
        """Webhook when configured and Telegram accepts it; otherwise the poll loop, as before."""
        if self._webhook is not None:
            try:
                await asyncio.wait_for(
                    bot.set_webhook(
                        self._webhook.url_for(reseller_profile_id),
                        secret_token=self._webhook.secret_for(reseller_profile_id),
                        drop_pending_updates=False,
                        request_timeout=20,
                    ),
                    timeout=WEBHOOK_SETUP_SECONDS,
                )
            except Exception:  # any failure falls back to polling, which always works
                log.warning("shop bot %s webhook not accepted; polling instead", reseller_profile_id, exc_info=True)
            else:
                self._webhook_ids.add(reseller_profile_id)
                return
        self._tasks[reseller_profile_id] = asyncio.create_task(
            self._poll_loop(reseller_profile_id, bot),
            name=f"reseller-bot-{reseller_profile_id}",
        )

    def webhook_bot(self, reseller_profile_id: int) -> Bot | None:
        """The running shop bot whose updates come by webhook, or None."""
        if reseller_profile_id not in self._webhook_ids:
            return None
        return self._bots.get(reseller_profile_id)

    async def accept_webhook_update(self, bot: Bot, update: Any) -> None:
        """Queue an update the shared webhook route received for one of this manager's bots."""
        await self._scheduler.submit(self.dispatcher, bot, update)

    async def stop_reseller(self, reseller_profile_id: int) -> None:
        """Stop a shop bot for good (token changed, shop off): Telegram stops posting its updates."""
        async with self._lock_for(reseller_profile_id):
            bot = self._bots.get(reseller_profile_id)
            if bot is not None and reseller_profile_id in self._webhook_ids:
                try:
                    await asyncio.wait_for(bot.delete_webhook(request_timeout=12), timeout=WEBHOOK_SETUP_SECONDS)
                except Exception:  # a webhook left behind only makes Telegram retry to a closed path
                    log.warning("shop bot %s webhook not removed", reseller_profile_id, exc_info=True)
            await self._stop_locked(reseller_profile_id)

    async def stop_by_user_id(self, reseller_user_id: int) -> None:
        async with SessionLocal() as session:
            result = await session.execute(
                select(ResellerProfile.id).where(ResellerProfile.user_id == reseller_user_id)
            )
            pid = result.scalar_one_or_none()
        if pid is not None:
            await self.stop_reseller(int(pid))

    def running_count(self) -> int:
        """Shop bots this process is running now (polling or on a webhook)."""
        return len(self._bots)

    async def restart_reseller_profile(self, profile_id: int) -> bool:
        async with SessionLocal() as session:
            row = await session.get(ResellerProfile, profile_id)
            if not row or not row.bot_token or not row.is_active:
                return False
            token = reveal_bot_token(row.bot_token)
            tg_id = row.bot_telegram_id
        return await self.start_reseller(profile_id, token, bot_telegram_id=tg_id)

    async def _stop_locked(self, reseller_profile_id: int) -> None:
        """Stop polling now; the bot's in-flight updates finish in the background.

        Cancelling the poll loop ends getUpdates at once, so a new bot for the same shop can start polling
        right away. The loop then drains its updates for up to STOP_GRACE_SEC, which a web request that
        changed the token, or the next shop in stop_all, should not wait for."""
        task = self._tasks.pop(reseller_profile_id, None)
        bot = self._bots.pop(reseller_profile_id, None)
        self._webhook_ids.discard(reseller_profile_id)
        if task is None and bot is None:
            return
        if task is not None:
            task.cancel()
        # A webhook bot has no poll loop to drain its updates; the stop task does it before closing.
        drain = self._scheduler.drain_bot if task is None and bot is not None else None
        finishing = asyncio.create_task(_finish_stop(task, bot, drain=drain), name=f"reseller-bot-stop-{reseller_profile_id}")
        self._stopping.add(finishing)
        finishing.add_done_callback(self._stopping.discard)

    async def stop_all(self) -> None:
        """Stop every shop bot and wait until all of them have finished draining, in parallel."""
        # Webhooks stay registered on shutdown: Telegram keeps the updates until the next start.
        for rid in list(self._bots.keys() | self._tasks.keys() | self._locks.keys()):
            async with self._lock_for(rid):
                await self._stop_locked(rid)
        stopping = set(self._stopping)
        if stopping:
            await asyncio.wait(stopping)

    async def _poll_loop(self, reseller_profile_id: int, bot: Bot) -> None:
        try:
            await poll_updates(
                bot,
                lambda update: self._scheduler.submit(self.dispatcher, bot, update),
                label=f"reseller bot {reseller_profile_id}",
            )
        finally:
            # Updates already taken from Telegram finish (or are cancelled) before the session closes.
            await self._scheduler.drain_bot(bot.id)
            try:
                await bot.session.close()
            except Exception:
                log.debug("_poll_loop: ignored failure", exc_info=True)

    def bot_for_token(self, token: str) -> Bot | None:
        token = (token or "").strip()
        for b in self._bots.values():
            if getattr(b, "token", None) == token:
                return b
        return None

    def bot_for_profile_id(self, reseller_profile_id: int) -> Bot | None:
        return self._bots.get(int(reseller_profile_id))

    def running(self) -> list[tuple[int, Bot]]:
        return list(self._bots.items())

    def profile_id_for_bot(self, bot: Bot) -> int | None:
        for rid, b in self._bots.items():
            if b is bot or b.token == bot.token:
                return rid
        return None


def get_reseller_bot_manager() -> ResellerBotManager | None:
    return _manager


async def _shop_menu_url(reseller_profile_id: int) -> str:
    from app.services.miniapp_shop import shop_menu_url

    async with SessionLocal() as session:
        profile = await session.get(ResellerProfile, int(reseller_profile_id))
        return await shop_menu_url(session, profile) if profile is not None else ""


async def resync_shop_menu_buttons(profile_ids: list[int] | None = None) -> None:
    """Point each running shop bot's «Open» at its Mini App, or clear it; one shop's failure skips only it."""
    from app.bot.chat_menu import sync_telegram_menu_button

    manager = get_reseller_bot_manager()
    if manager is None:
        return
    targets = manager.running() if profile_ids is None else [
        (pid, manager.bot_for_profile_id(pid)) for pid in profile_ids
    ]
    for profile_id, bot in targets:
        if bot is None:
            continue
        try:
            menu_url = await _shop_menu_url(profile_id)
            await sync_telegram_menu_button(bot, allow_miniapp=bool(menu_url), url=menu_url or None)
        except Exception:
            log.warning("shop menu button sync failed profile=%s", profile_id, exc_info=True)


_menu_sync_tasks: set[asyncio.Task] = set()


def schedule_shop_menu_sync(profile_ids: list[int] | None = None) -> None:
    """Re-sync menu buttons after a settings change, without holding the request open."""
    task = asyncio.create_task(resync_shop_menu_buttons(profile_ids), name="shop-menu-sync")
    _menu_sync_tasks.add(task)
    task.add_done_callback(_menu_sync_tasks.discard)


# Default for ``shop_id``: fall back to the shop the customer is attributed to.
ATTRIBUTED_SHOP = object()


class ShopBotUnavailable(ValueError):
    """The shop a message is about has no running or configured bot of its own."""


async def open_notify_bot_for_user(session, user, *, shop_id=ATTRIBUTED_SHOP) -> tuple[Bot, bool]:
    """Return (bot, should_close) for notifying a customer.

    ``shop_id`` is the shop the message is about (an order's or the acting staff's shop;
    None = platform). Without it the customer's attributed shop is used, which is wrong
    for a person who buys from several shops, so callers that know the shop pass it.
    A shop's message goes through that shop's bot only: when it has none, ``ShopBotUnavailable``
    is raised instead of sending shop data through the platform token. Platform messages
    use a short-lived main-bot instance that the caller must close.

    Always returns a bot with HTML parse_mode so format_message / <b> tags render.
    """
    reseller_id = getattr(user, "reseller_id", None) if shop_id is ATTRIBUTED_SHOP else shop_id
    if reseller_id:
        bot, should_close = await open_notify_bot_for_reseller(session, int(reseller_id))
        if bot is None:
            raise ShopBotUnavailable("ربات این فروشگاه برای ارسال پیام در دسترس نیست")
        return bot, should_close
    return open_platform_notify_bot(), True


def open_platform_notify_bot() -> Bot:
    """A short-lived main-bot instance for platform messages; the caller closes its session."""
    from app.bot import create_bot  # app.bot imports the services; a top-level import would be circular

    return create_bot()


async def open_notify_bot_for_reseller(session, reseller_user_id: int) -> tuple[Bot | None, bool]:
    """Return (shop_bot, should_close) for notifying shop staff.

    Prefers the running dedicated bot; falls back to an ephemeral bot from stored token.
    Returns (None, False) when the shop has no bot token.
    """
    from app.bot import create_bot
    from app.services.resellers import get_reseller_profile

    profile = await get_reseller_profile(session, int(reseller_user_id))
    if not profile or not profile.is_active:
        return None, False
    mgr = get_reseller_bot_manager()
    if mgr:
        shop = mgr.bot_for_profile_id(int(profile.id))
        if shop is not None:
            return shop, False
    token = (reveal_bot_token(profile.bot_token) or "").strip()
    if token:
        return create_bot(token), True
    # No dedicated bot yet — do not fall back to main bot (ACL would break on platform bot)
    return None, False


def init_reseller_bot_manager(dispatcher: Dispatcher, *, webhook: ShopWebhookConfig | None = None) -> ResellerBotManager:
    global _manager
    _manager = ResellerBotManager(dispatcher, webhook=webhook)
    return _manager


async def lookup_reseller_by_bot_token(session, token: str) -> dict[str, Any] | None:
    """Resolve active reseller profile that owns this bot token (cached briefly)."""
    import time

    token = (token or "").strip()
    if not token:
        return None
    now = time.monotonic()
    cached = _TOKEN_LOOKUP_CACHE.get(token)
    if cached is not None:
        at, payload = cached
        if now - at < _TOKEN_LOOKUP_TTL:
            return dict(payload) if payload else None
    token_hash = hash_bot_token(token)
    row = None
    if token_hash:
        result = await session.execute(
            select(ResellerProfile).where(
                ResellerProfile.bot_token_hash == token_hash,
                ResellerProfile.is_active.is_(True),
            )
        )
        row = result.scalar_one_or_none()
    if row is None:
        # Legacy plaintext rows (pre-encryption) — match then lazy-upgrade hash/seal
        result = await session.execute(
            select(ResellerProfile).where(
                ResellerProfile.bot_token == token,
                ResellerProfile.is_active.is_(True),
            )
        )
        row = result.scalar_one_or_none()
        if row is not None and token_hash:
            try:
                from app.services.secret_box import seal_bot_token

                sealed = seal_bot_token(token)
                if sealed:
                    row.bot_token = sealed
                    row.bot_token_hash = token_hash
                    await session.commit()
            except Exception:
                log.debug("lookup_reseller_by_bot_token: ignored failure", exc_info=True)
    if not row:
        _TOKEN_LOOKUP_CACHE[token] = (now, None)
        return None
    payload = {
        "profile_id": row.id,
        "user_id": row.user_id,
        "bot_username": row.bot_username,
        "bot_telegram_id": row.bot_telegram_id,
    }
    _TOKEN_LOOKUP_CACHE[token] = (now, payload)
    return dict(payload)


def clear_reseller_token_cache() -> None:
    _TOKEN_LOOKUP_CACHE.clear()



async def start_reseller_bot_for_profile(profile_id: int) -> bool:
    mgr = get_reseller_bot_manager()
    if not mgr:
        return False
    return await mgr.restart_reseller_profile(profile_id)


async def sync_reseller_bot_runtime(profile: ResellerProfile) -> None:
    """Stop or start the dedicated shop bot to match ``profile.is_active`` after a commit.

    Soft-deactivate must clear the token lookup cache and cancel polling so updates are
    not handled on a stale ``bot._pgclock_reseller`` cache. Reactivate restarts when a
    token and completed setup are present (same rule as ``start_all``).
    """
    clear_reseller_token_cache()
    mgr = get_reseller_bot_manager()
    if mgr is None:
        return
    profile_id = int(profile.id)
    if not bool(profile.is_active):
        await mgr.stop_reseller(profile_id)
        return
    if profile.bot_token and profile.setup_completed_at:
        await mgr.restart_reseller_profile(profile_id)


async def _finish_stop(
    task: asyncio.Task | None, bot: Bot | None, *, drain: Callable[[int], Awaitable[None]] | None = None,
) -> None:
    """Wait for a cancelled poll loop (or ``drain``) to finish the bot's updates, then close its session."""
    if drain is not None and bot is not None:
        await drain(bot.id)
    if task is not None:
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            log.warning("reseller bot poll loop ended with an error while stopping", exc_info=True)
    if bot is not None:
        try:
            await bot.session.close()
        except Exception:
            log.debug("closing a stopped reseller bot session failed", exc_info=True)
