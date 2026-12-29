from __future__ import annotations

import asyncio
import gc
import logging
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from aiogram import Bot
from fastapi import FastAPI
from sqlalchemy import select

from app.api.app import create_api_app
from app.api.old_links_server import HTTPS_PORT, old_links_server, serve_old_domain
from app.api.telegram_webhook_pages import register_telegram_webhook
from app.bot import create_bot, create_dispatcher
from app.bot.chat_menu import sync_telegram_menu_button
from app.config import get_settings
from app.db.models import Plan
from app.db.session import SessionLocal, init_db
from app.services.bot_updates import get_update_scheduler
from app.jobs.scheduler import run_catch_up, run_lite_mode_apply, start_background_scheduler, start_scheduler, stop_scheduler
from app.services.home_overview import close_bot_probe_client
from app.services.old_links_domain import own_certificate
from app.services.optional_packages import start_background_install
from app.services.outbound_proxy import startup_summary
from app.services.restore_recovery import confirm_restore_boot, recover_interrupted_restore
from app.services.update_boot_guard import confirm_update_boot
from app.services.pasarguard import get_pg
from app.services.reseller_bots import init_reseller_bot_manager
from app.services.service_startup import BotRuntime
from app.services.setup_wizard import SETUP_ENTRY_FILE, is_setup_complete, persist_setup_entry_url
from app.services.shop_bot_webhook import shop_webhook_config
from app.services.terminal_text import install_english_logging
from app.services.users import ensure_default_settings, get_all_settings
from app.services.web_auth import load_web_admin

# The journal is read over SSH: every line is English (see services.terminal_text).
install_english_logging(level=logging.INFO, fmt="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("pgclock")

# httpx logs full request URLs at INFO — bot tokens in api.telegram.org/bot{token}/…
# must never land in journald.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
# Two lines for every run of every timer job, more than a line a second; failed, late and skipped runs are warnings.
logging.getLogger("apscheduler.executors").setLevel(logging.WARNING)

# Telegram keeps its delivery connection open between updates. With uvicorn's default of 5 seconds nearly every
# tap after a short pause paid for a new TCP and TLS handshake first. Longer than nginx's 60 seconds, so a proxy
# in front closes an idle connection before this server does.
HTTP_KEEP_ALIVE_SECONDS = 75


async def seed_demo_plan() -> None:
    async with SessionLocal() as session:
        await ensure_default_settings(session)
        # Loading the platform settings mirrors the date calendar switch before the first message or page.
        await get_all_settings(session)
        result = await session.execute(select(Plan).limit(1))
        if result.scalar_one_or_none() is None:
            session.add(
                Plan(
                    name="ماهانه ۳۰ گیگ",
                    description="پلن شروع — قالب را از وب‌پنل تنظیم کنید",
                    price=150000,
                    duration_days=30,
                    data_limit_gb=30,
                    pg_template_id=None,
                    is_active=True,
                    sort_order=1,
                )
            )
            session.add(
                Plan(
                    name="ماهانه نامحدود",
                    description="حجم نامحدود یک‌ماهه",
                    price=250000,
                    duration_days=30,
                    data_limit_gb=None,
                    is_active=True,
                    sort_order=2,
                )
            )
            await session.commit()
            logger.info("Seeded demo plans")
        try:
            from app.services.resellers import ensure_current_capacity_reseller_plan

            await ensure_current_capacity_reseller_plan(session)
            await session.commit()
        except Exception:
            logger.exception("ensure current_capacity reseller plan failed")
            try:
                await session.rollback()
            except Exception:
                logger.debug("seed_demo_plan: ignored failure", exc_info=True)


def announce_panel_entry(creds: dict, entry: str) -> None:
    """Log where the web panel is; before setup, point to the protected hint file, not the gate URL."""
    if not creds.get("password") or not is_setup_complete():
        setup_url = persist_setup_entry_url(entry.rstrip("/"))
        if setup_url:
            # Never write the one-time gate token itself into logs — logs are
            # often shipped to aggregators / broader-read files than the
            # 0600 hint file persist_setup_entry_url() already wrote.
            logger.warning(
                "First-run wizard ready (valid 15 min) — read the one-time "
                "setup URL from %s (root/owner-only) or open %s and use the "
                "printed gate token.",
                SETUP_ENTRY_FILE,
                entry,
            )
    else:
        logger.info(
            "Web panel ready · user=%s · %s",
            creds.get("username") or "admin",
            entry,
        )


def settle_startup_objects() -> None:
    """Exempt what startup created from later garbage collections.

    Modules, models and handlers live as long as the process. Walking hundreds of thousands of them again in
    every full collection stopped all bots and pages for up to half a second.
    """
    gc.collect()
    gc.freeze()


async def attach_bot(bot: Bot) -> None:
    """Once Telegram answers: the menu button and the jobs that send messages."""
    try:
        await asyncio.wait_for(sync_telegram_menu_button(bot, allow_miniapp=True), timeout=20)
    except Exception:
        logger.debug("sync telegram menu button failed", exc_info=True)
    try:
        start_scheduler(bot)
    except Exception:
        logger.exception("Scheduler failed to start")
    else:
        # The bot's jobs were just added on their own timers.
        await run_lite_mode_apply()
        await run_catch_up()


def serve_panel(api: FastAPI, ssl_kwargs: dict[str, str]) -> None:
    """Run the web server until the process is told to stop."""
    settings = get_settings()
    options = {
        "host": settings.web_host,
        "port": settings.web_port,
        "log_level": "info",
        # uvicorn's own logging config would bypass the English formatter; its loggers propagate to root.
        "log_config": None,
        "timeout_keep_alive": HTTP_KEEP_ALIVE_SECONDS,
        **ssl_kwargs,
    }
    if ssl_kwargs and settings.web_port == HTTPS_PORT and own_certificate() is not None:
        _serve_two_domains(api, options)
    else:
        uvicorn.run(api, **options)


def _serve_two_domains(api: FastAPI, options: dict[str, Any]) -> None:
    """The panel holds port 443 itself and also answers the domain of the bot it was moved from."""
    config = uvicorn.Config(api, **options)
    config.load()
    if config.ssl is not None:
        serve_old_domain(config.ssl)
    server = uvicorn.Server(config)
    server.run()
    if not server.started:
        raise SystemExit("The web panel did not start — see journalctl -u pgclockbot")


def main() -> None:
    # Always reload settings from project .env
    get_settings.cache_clear()
    settings = get_settings()
    has_token = bool((settings.bot_token or "").strip())
    bot = None
    dp = None
    if has_token:
        try:
            bot = create_bot()
            dp = create_dispatcher()
        except Exception:
            logger.exception("Bot init failed — starting web panel only")
            bot = None
            dp = None
    # Opt-in (SHOP_BOT_WEBHOOK): shop bots use the main bot's public HTTPS origin; None keeps them polling.
    shop_webhook = shop_webhook_config() if dp is not None else None

    @asynccontextmanager
    async def lifespan(app):
        # A restore cut off by a crash, or restored data the service cannot start on, is undone here
        # before the database is opened. A rollback that put the previous .env back needs a new process.
        # The updated code got this far, so a crash from here on is not the update's to undo.
        await asyncio.to_thread(confirm_update_boot)
        if await asyncio.to_thread(recover_interrupted_restore):
            raise SystemExit("Backup restore rolled back — restarting with the previous settings")
        logger.info(startup_summary())
        # uvicorn binds ONLY after this startup finishes. A hung Postgres
        # connect previously left systemd "active" with nothing on WEB_PORT.
        try:
            await asyncio.wait_for(init_db(), timeout=120)
        except asyncio.TimeoutError:
            logger.error(
                "Database init timed out after 120s — check PostgreSQL is up, "
                "DATABASE_URL password/HBA, and listen_addresses"
            )
            raise SystemExit("Database init timed out (PostgreSQL unreachable?)") from None
        except Exception:
            logger.exception(
                "Database init failed — panel will not listen until DATABASE_URL works"
            )
            raise SystemExit("Database init failed — see journalctl -u pgclockbot") from None

        from app.services.setup_wizard import ensure_web_secret

        try:
            ensure_web_secret()
        except Exception:
            logger.exception("ensure_web_secret failed")
            raise SystemExit("WEB_SECRET could not be persisted — check .env permissions") from None

        try:
            from app.services.service_control import ensure_restart_helper

            ok_h, msg_h = ensure_restart_helper()
            logger.info("Restart helper: %s", msg_h if ok_h else f"skip — {msg_h}")
        except Exception:
            logger.debug("restart helper bootstrap skipped", exc_info=True)
        # Packages a release added after requirements.txt was frozen; an older updater does not install them.
        start_background_install()
        try:
            await seed_demo_plan()
        except Exception:
            logger.exception("Demo plan seed failed — continuing")

        try:
            start_background_scheduler()
        except Exception:
            logger.exception("Background scheduler failed to start")
        else:
            await run_lite_mode_apply()
            await run_catch_up()

        # Telegram is contacted in the background: the panel opens now, however slow or blocked Telegram is.
        runtime = None
        if bot is None or dp is None:
            logger.warning(
                "Web panel only mode (no bot yet). Open http://%s:%s/ to finish setup.",
                settings.web_host,
                settings.web_port,
            )
        else:
            runtime = BotRuntime(bot, dp, init_reseller_bot_manager(dp, webhook=shop_webhook), attach_bot)
            runtime.start()

        # Startup finished on the restored data: the copies kept for undoing the restore can go.
        try:
            await asyncio.to_thread(confirm_restore_boot)
        except OSError:
            logger.warning("could not drop the undo copies of the last restore", exc_info=True)

        await old_links_server.restart()
        settle_startup_objects()
        try:
            yield
        finally:
            await old_links_server.stop()
            stop_scheduler()
            if runtime is not None:
                try:
                    await runtime.stop()
                except Exception:
                    logger.exception("Telegram shutdown failed")
            # Webhook updates run outside their request: let them finish before the bot session closes.
            await get_update_scheduler().drain_all()
            if dp is not None:
                try:
                    await dp.storage.close()
                except Exception:
                    logger.warning("the last conversation steps were not stored", exc_info=True)
            if bot is not None and settings.webhook_url.strip():
                try:
                    await bot.delete_webhook(drop_pending_updates=False)
                except Exception:
                    logger.debug("lifespan: ignored failure", exc_info=True)
            try:
                await get_pg().close()
            except Exception:
                logger.debug("lifespan: ignored failure", exc_info=True)
            try:
                await close_bot_probe_client()
            except Exception:
                logger.debug("lifespan: ignored failure", exc_info=True)
            if bot is not None:
                try:
                    await bot.session.close()
                except Exception:
                    logger.debug("lifespan: ignored failure", exc_info=True)

    api = create_api_app(lifespan=lifespan)

    from app.services.setup_wizard import telegram_webhook_endpoint

    _wh_base, _wh_path, _wh_full = telegram_webhook_endpoint(
        settings.webhook_url, settings.webhook_path
    )
    if bot is not None and dp is not None and _wh_base:
        from app.services.webhook_secret import ensure_webhook_secret

        webhook_secret = (settings.webhook_secret_token or "").strip() or ensure_webhook_secret()
        register_telegram_webhook(api, path=_wh_path, bot=bot, dp=dp, secret=webhook_secret)

    if shop_webhook is not None:
        from app.api.shop_bot_webhook_pages import register_shop_bot_webhook

        register_shop_bot_webhook(api, config=shop_webhook)

    from app.services.web_auth import repair_web_admin_from_env

    # Migrate from .env only when web_admin.json is missing — never reset panel password
    try:
        creds = repair_web_admin_from_env() if is_setup_complete() else load_web_admin()
    except Exception:
        creds = load_web_admin()

    from app.services.ssl_certs import sync_tls_env, uvicorn_ssl_kwargs, verify_tls_material

    try:
        if sync_tls_env():
            logger.info("TLS certificate paths written to .env")
    except OSError:
        logger.warning("could not write TLS certificate paths to .env", exc_info=True)
    ssl_kwargs = uvicorn_ssl_kwargs() or {}
    if ssl_kwargs:
        check = verify_tls_material()
        if not check.get("ok"):
            # Do NOT silently fall back to HTTP — browsers get ERR_CONNECTION_CLOSED
            # when clients speak TLS to a plain-HTTP listener (and install health
            # would keep probing https:// while the process looks "active").
            logger.error("TLS enabled but cert/key not loadable: %s", check.get("error"))
            raise SystemExit(f"TLS cert not loadable: {check.get('error')}")
        logger.info("TLS enabled · cert=%s", ssl_kwargs.get("ssl_certfile"))

    # Public URL for setup gate (never 0.0.0.0; prefer real IP / HTTPS host).
    try:
        from app.services.setup_wizard import default_http_panel_url
        from app.services.ssl_certs import public_panel_base_url

        if ssl_kwargs:
            entry = (public_panel_base_url() or "").rstrip("/") + "/"
        else:
            entry = default_http_panel_url(web_port=settings.web_port).rstrip("/") + "/"
    except Exception:
        scheme = "https" if ssl_kwargs else "http"
        host_hint = settings.web_host if settings.web_host not in {"0.0.0.0", "::"} else "127.0.0.1"
        entry = f"{scheme}://{host_hint}:{settings.web_port}/"
    if not entry or entry == "/":
        scheme = "https" if ssl_kwargs else "http"
        entry = f"{scheme}://127.0.0.1:{settings.web_port}/"

    announce_panel_entry(creds, entry)

    serve_panel(api, ssl_kwargs)


if __name__ == "__main__":
    main()
