from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from aiogram import Bot
from apscheduler.events import (
    EVENT_JOB_ERROR,
    EVENT_JOB_EXECUTED,
    EVENT_JOB_MAX_INSTANCES,
    EVENT_JOB_SUBMITTED,
    JobEvent,
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import or_, select

from app.db.models import BotUser, ResellerProfile, UserService
from app.db.session import SessionLocal
from app.jobs.admin_subscription_cleanup import run_admin_subscription_cleanup
from app.jobs.account_holds import run_account_holds
from app.jobs.bot_profile_photo import run_bot_profile_photo_sync
from app.jobs.bot_state_purge import run_bot_state_purge
from app.jobs.cancellation_notifications import run_cancellation_notifications
from app.jobs.chat_message_purge import run_chat_message_purge
from app.jobs.connection_status import run_connection_status
from app.jobs.customer_notices import run_customer_notices
from app.jobs.outage_alerts import run_outage_alerts
from app.jobs.service_freezes import run_service_freezes
from app.jobs.service_holds import run_service_holds
from app.jobs.representative_families import run_representative_families, run_representative_roles
from app.jobs.restore_review_job import run_restore_review
from app.jobs.reward_followups import run_reward_followups
from app.jobs.service_transfers import run_service_transfers
from app.jobs.shop_closing import run_shop_closing_job
from app.jobs.shop_connect import run_shop_connect_job
from app.jobs.shop_handover import run_shop_handover_job
from app.jobs.service_link_resets import run_service_link_resets
from app.jobs.service_activity import SWEEP_MINUTES as ACTIVITY_SWEEP_MINUTES, run_service_activity
from app.jobs.panel_alert_notifications import run_panel_alert_notifications
from app.jobs.ssl_renewal import CHECK_HOURS as SSL_CHECK_HOURS, run_ssl_renewal
from app.jobs.ticket_auto_close import run_ticket_auto_close
from app.jobs.ticket_reminders import run_ticket_reminders
from app.jobs.panel_link_names import NAMES_REFRESH_MINUTES, run_panel_link_names
from app.jobs.payg_rate_notices import run_payg_rate_notices
from app.jobs.paid_order_recovery import run_paid_order_recovery
from app.jobs.pg_bulk_changes import run_pg_bulk_changes
from app.jobs.pg_link_watchdog import run_pg_link_watchdog
from app.jobs.pg_node_alerts import run_pg_node_alerts
from app.jobs.service_cleanup import run_service_cleanup
from app.jobs.switch_reverts import run_switch_reverts
from app.jobs.user_photo_cache import run_user_photo_prune
from app.jobs.volume_external_sync import run_volume_external_sync
from app.jobs.start_watch import START_WATCH_CHECK_MINUTES, run_start_watch
from app.jobs.stale_receipts import SWEEP_MINUTES as STALE_RECEIPT_MINUTES, run_stale_receipt_sweep
from app.jobs.verifier_handoff import HANDOFF_CHECK_MINUTES, run_verifier_handoff
from app.services.referral_rewards import mature_rewards as mature_referral_rewards
from app.services.reward_grants import expire_grants as expire_reward_grants
from app.services.reward_grants import mature_grants as mature_reward_grants
from app.services.service_gift_delivery import sync_service_gifts
from app.services.db_safe import rollback_quiet
from app.jobs.channel_posts import CHANNEL_POSTS_CHECK_MINUTES, run_channel_posts_tick
from app.jobs.webhook_watch import run_webhook_watch
from app.services.alert_rearm import Thresholds, rearm_flagged_alerts
from app.services.alert_thresholds import (
    AlertThreshold,
    time_is_low,
    time_threshold,
    traffic_is_low,
    traffic_threshold,
)
from app.services.finance_monthly_report import deliver_monthly_reports
from app.services.daily_report_delivery import deliver_daily_reports
from app.services.job_trigger import register_job_interval_setter, register_job_runner
from app.services.formatting import parse_expire
from app.services.first_connect import CHECK_INTERVAL_MINUTES as FIRST_CONNECT_CHECK_MINUTES, run_first_connect_watch
from app.services.first_use_nudge import CHECK_INTERVAL_MINUTES as FIRST_USE_CHECK_MINUTES
from app.services.restore_review import REVIEW_JOB
from app.services.job_schedule import SLOW_INTERVAL, catch_up_times, load_last_runs, recorded
from app.services.job_metrics import install_job_error_handler, job_metrics, tracked_job
from app.services.lite_mode import apply_lite_mode, lite_mode_on
from app.services.panel_user_batch import panel_infos
from app.services.pasarguard import get_pg
from app.services.usage_alert_rich import UsageFacts, period_traffic, send_usage_alert
from app.services.webhook_watch import WEBHOOK_CHECK_MINUTES
from app.services.usage_alerts import (
    ALERT_CHECK_INTERVAL_HOURS,
    ALERT_TIME,
    ALERT_TRAFFIC,
    AlertExtras,
    SentAlert,
    alert_extras,
    claim_usage_alerts,
    period_seconds,
    plan_durations,
    release_usage_alerts,
    replace_previous_alerts,
    usage_alert_key,
)

logger = logging.getLogger(__name__)
scheduler = AsyncIOScheduler()


@dataclass(frozen=True, slots=True)
class _PendingAlert:
    """A low-time or low-volume alert one batch decided to send."""

    kind: str
    service: UserService
    user: BotUser
    bot: Bot
    ui: dict
    facts: UsageFacts
    extras: AlertExtras


async def _send_claimed_alerts(session, pending: list[_PendingAlert], *, now: datetime) -> list[SentAlert]:
    """Claim the batch's alerts, commit the claim, then send the ones this run won.

    An alert that fails to send is released, so the next run tries it again.
    """
    won: dict[str, set[int]] = {}
    for kind in (ALERT_TIME, ALERT_TRAFFIC):
        ids = [int(item.service.id) for item in pending if item.kind == kind]
        won[kind] = await claim_usage_alerts(session, kind, ids)
    await session.commit()
    sent: list[SentAlert] = []
    failed: dict[str, list[int]] = {ALERT_TIME: [], ALERT_TRAFFIC: []}
    for item in pending:
        service_id = int(item.service.id)
        if service_id not in won[item.kind]:
            continue
        try:
            alert = await send_usage_alert(
                item.bot, item.user.telegram_id, item.ui, item.kind, item.facts, now=now, extras=item.extras
            )
        except Exception:
            logger.debug("%s alert send failed tg=%s", item.kind, item.user.telegram_id, exc_info=True)
            failed[item.kind].append(service_id)
            continue
        sent.append((item.bot, usage_alert_key(item.kind, service_id), alert))
    for kind, ids in failed.items():
        await release_usage_alerts(session, kind, ids)
    return sent


def record_job_event(event: JobEvent) -> None:
    """Feed run time, failures and overlapping runs of every job into ``job_metrics``."""
    if event.code == EVENT_JOB_SUBMITTED:
        job_metrics.mark_started(event.job_id)
    elif event.code == EVENT_JOB_EXECUTED:
        job_metrics.mark_finished(event.job_id, succeeded=True)
    elif event.code == EVENT_JOB_ERROR:
        job_metrics.mark_finished(event.job_id, succeeded=False)
    elif event.code == EVENT_JOB_MAX_INSTANCES:
        job_metrics.mark_overlap(event.job_id)


scheduler.add_listener(
    record_job_event, EVENT_JOB_SUBMITTED | EVENT_JOB_EXECUTED | EVENT_JOB_ERROR | EVENT_JOB_MAX_INSTANCES
)

# Where the next alert re-arm sweep continues (in memory: a restart simply starts from the beginning).
_rearm_after_id = 0


def _resolve_send_bot(
    main_bot: Bot,
    reseller_user_id: int | None,
    profile_by_user: dict[int, int],
) -> Bot | None:
    """The bot that may alert this shop's customers: the platform bot, or the shop's own (None if it has none)."""
    if not reseller_user_id:
        return main_bot
    from app.services.reseller_bots import get_reseller_bot_manager

    mgr = get_reseller_bot_manager()
    pid = profile_by_user.get(int(reseller_user_id)) if mgr else None
    if mgr is None or pid is None:
        return None
    return mgr.bot_for_profile_id(int(pid))


async def check_expiring_services(bot: Bot) -> None:
    async with SessionLocal() as session:
        from app.services.users import get_all_settings, on

        settings_cache: dict[int | None, dict] = {}

        async def ui_for(reseller_user_id: int | None) -> dict:
            key = int(reseller_user_id) if reseller_user_id else None
            if key not in settings_cache:
                settings_cache[key] = await get_all_settings(session, reseller_id=key)
            return settings_cache[key]

        global_ui = await ui_for(None)
        # Fast path: if platform alerts are off, only bother when a reseller shop enables them.
        reseller_ids_with_alerts: set[int] = set()
        platform_on = on(global_ui.get("user_alert_low_enabled", "0"))
        if not platform_on:
            from app.db.models import ResellerSetting

            # One query for the alert flag — avoid N× full get_all_settings just to discover shops
            rows = (
                await session.execute(
                    select(ResellerSetting.reseller_user_id, ResellerSetting.value).where(
                        ResellerSetting.key == "user_alert_low_enabled",
                        ResellerSetting.reseller_user_id.in_(
                            select(ResellerProfile.user_id).where(
                                ResellerProfile.is_active.is_(True)
                            )
                        ),
                    )
                )
            ).all()
            for rid, raw in rows:
                if rid is not None and on(raw or "0"):
                    reseller_ids_with_alerts.add(int(rid))
            if not reseller_ids_with_alerts:
                return

        profiles = (
            await session.execute(
                select(ResellerProfile.user_id, ResellerProfile.id).where(
                    ResellerProfile.is_active.is_(True),
                    ResellerProfile.bot_token.is_not(None),
                )
            )
        ).all()
        profile_by_user = {int(uid): int(pid) for uid, pid in profiles if uid is not None}

        pg = get_pg()
        now = datetime.now(timezone.utc)
        batch_size = 150
        last_id = 0

        while True:
            # Keyset batches — avoid loading every pending service in one query.
            svc_q = (
                select(UserService)
                .where(
                    UserService.subscription_token.is_not(None),
                    # The customer turned this service's alerts off in the Mini App.
                    UserService.alerts_muted.is_(False),
                    or_(
                        UserService.notified_expire.is_(False),
                        UserService.notified_traffic.is_(False),
                    ),
                    UserService.id > last_id,
                )
                .order_by(UserService.id)
                .limit(batch_size)
            )
            if not platform_on and reseller_ids_with_alerts:
                # Narrow to shops that actually have alerts on before PG fan-out
                svc_q = svc_q.where(UserService.shop_id.in_(reseller_ids_with_alerts))
            services = list((await session.execute(svc_q)).scalars().all())
            if not services:
                break
            last_id = int(services[-1].id)

            # Prefetch users for alert eligibility before any remote PG call
            user_ids = {svc.bot_user_id for svc in services}
            users_by_id: dict[int, BotUser] = {}
            if user_ids:
                rows = (
                    await session.execute(select(BotUser).where(BotUser.id.in_(user_ids)))
                ).scalars().all()
                users_by_id = {u.id: u for u in rows}

            eligible: list[tuple[UserService, BotUser, dict, AlertThreshold, AlertThreshold, int | None]] = []
            for svc in services:
                user = users_by_id.get(svc.bot_user_id)
                if not user or user.is_blocked:
                    continue

                if svc.shop_needs_review:
                    continue
                rid = int(svc.shop_id) if svc.shop_id else None
                if not platform_on:
                    if rid is None or rid not in reseller_ids_with_alerts:
                        continue

                ui = await ui_for(rid)
                if not on(ui.get("user_alert_low_enabled", "0")):
                    continue

                eligible.append((svc, user, ui, traffic_threshold(ui), time_threshold(ui), rid))

            if not eligible:
                if len(services) < batch_size:
                    break
                continue

            extras_by_shop = {
                shop: await alert_extras(
                    session, [item[0] for item in eligible if item[5] == shop], shop_id=shop, ui=await ui_for(shop)
                )
                for shop in {item[5] for item in eligible}
            }
            plan_days = await plan_durations(session, [item[0] for item in eligible])
            pending: list[_PendingAlert] = []

            # End the read transaction: no connection waits idle in a transaction on the panel or
            # Telegram. Loaded rows stay usable (expire_on_commit=False); the flags set below are
            # written by the commit after the batch.
            await session.commit()
            infos = await panel_infos(pg, [item[0] for item in eligible])

            for (svc, user, _ui, traffic_limit, time_limit, shop_rid), info in zip(eligible, infos):
                if not info:
                    continue
                from app.services.bot_user_admin import sync_service_quota_cache
                from app.services.service_live_info import validate_service_info

                cached_info = validate_service_info(info)
                if cached_info.get("status") and "expire" in cached_info:
                    sync_service_quota_cache(svc, info=cached_info)
                send_bot = _resolve_send_bot(bot, shop_rid, profile_by_user)
                if send_bot is None:
                    continue  # the shop's own bot is not running: never alert its customers from the platform bot
                extras = extras_by_shop[shop_rid]

                expire = parse_expire(info.get("expire"))
                traffic = period_traffic(svc, info)
                facts = UsageFacts(service_id=svc.id, service_name=svc.pg_username or "", expire=expire, traffic=traffic)

                # --- remaining TIME ---
                if not svc.notified_expire and expire:
                    created = svc.created_at
                    if created and created.tzinfo is None:
                        created = created.replace(tzinfo=timezone.utc)
                    period = period_seconds(
                        plan_days=plan_days.get(int(svc.plan_id)) if svc.plan_id else None,
                        created_at=created,
                        expire=expire,
                    )
                    if time_is_low((expire - now).total_seconds(), period, time_limit):
                        pending.append(_PendingAlert(ALERT_TIME, svc, user, send_bot, _ui, facts, extras))

                # --- remaining TRAFFIC ---
                if not svc.notified_traffic and traffic and traffic_is_low(*traffic, traffic_limit):
                    pending.append(_PendingAlert(ALERT_TRAFFIC, svc, user, send_bot, _ui, facts, extras))

            sent_alerts = await _send_claimed_alerts(session, pending, now=now)
            await session.commit()
            await replace_previous_alerts(session, sent_alerts)
            if len(services) < batch_size:
                break

        async def thresholds_for(shop_id: int | None) -> Thresholds:
            shop_ui = await ui_for(shop_id)
            return (
                on(shop_ui.get("user_alert_low_enabled", "0")),
                traffic_threshold(shop_ui),
                time_threshold(shop_ui),
            )

        try:
            global _rearm_after_id
            result = await rearm_flagged_alerts(session, pg, thresholds_for, now=now, after_id=_rearm_after_id)
            _rearm_after_id = result.next_after_id
        except Exception:  # noqa: BLE001 - the sweep is best effort; the next run tries again
            logger.warning("alert re-arm sweep failed", exc_info=True)
            await session.rollback()



# Track last billing run so tick minutes setting works without reschedule
_last_billing_tick_at: float | None = None


async def run_reseller_billing_tick() -> None:
    """Periodic PAYG usage charge; respects billing_tick_minutes setting."""
    global _last_billing_tick_at
    import time

    async with SessionLocal() as session:
        try:
            from app.services.billing import get_tick_minutes, is_billing_enabled, run_billing_tick

            if not await is_billing_enabled(session):
                return
            mins = await get_tick_minutes(session)
            now = time.monotonic()
            if _last_billing_tick_at is not None and (now - _last_billing_tick_at) < mins * 60:
                return
            stats = await run_billing_tick(session)
            _last_billing_tick_at = now
            if stats.get("checked"):
                logger.info("billing tick %s", stats)
        except Exception:
            await rollback_quiet(session)
            logger.exception("billing tick failed")
        await _run_payg_reconcile(session)


async def run_cashback_mature_job() -> None:
    """Every 5 minutes: credit cashback whose hold has passed, once each."""
    async with SessionLocal() as session:
        try:
            from app.services.cashback import mature_grants

            credited = await mature_grants(session)
            if credited:
                logger.info("cashback credited %s", credited)
        except Exception:
            logger.exception("cashback maturity failed")


async def run_referral_reward_job() -> None:
    """Every 5 minutes: credit referral rewards whose wait has passed, once each."""
    async with SessionLocal() as session:
        try:
            credited = await mature_referral_rewards(session)
            if credited:
                logger.info("referral rewards credited %s", credited)
        except Exception:
            logger.exception("referral reward maturity failed")


async def run_reward_grant_job() -> None:
    """Every 5 minutes: make gifts whose hold passed usable, close gifts past their deadline, and
    move service gifts whose order staff settled."""
    async with SessionLocal() as session:
        try:
            ready = await mature_reward_grants(session)
            expired = await expire_reward_grants(session)
            if ready or expired:
                logger.info("reward grants ready %s expired %s", ready, expired)
        except Exception:
            logger.exception("reward grant job failed")
            await rollback_quiet(session)
        try:
            synced = await sync_service_gifts(session)
            if synced:
                logger.info("service gifts settled from their orders %s", synced)
        except Exception:
            logger.exception("service gift sync failed")


async def run_coupon_winback_job() -> None:
    """Every 6 hours: win-back coupons for customers who stopped buying, once per lapse."""
    async with SessionLocal() as session:
        try:
            from app.services.coupon_winback import issue_winback_coupons

            issued = await issue_winback_coupons(session)
            if issued:
                logger.info("win-back coupons issued %s", issued)
        except Exception:
            logger.exception("win-back coupons failed")


async def run_credit_cycle_job() -> None:
    """Hourly: close last month's credit statements, settle paid debt, apply the overdue ladder."""
    async with SessionLocal() as session:
        try:
            from app.services.credit_cycle import run_credit_cycle

            stats = await run_credit_cycle(session)
            if stats.get("shops"):
                logger.info("credit cycle %s", stats)
        except Exception:
            logger.exception("credit cycle failed")


async def _run_payg_reconcile(session) -> None:
    """Charge PAYG shops for user changes made in the panel outside the bot."""
    try:
        from app.services.pasarguard import get_pg
        from app.services.payg_reconcile import run_payg_reconcile

        stats = await run_payg_reconcile(session, get_pg())
        if stats.shops or stats.swept:
            logger.info("payg reconcile %s", stats)
    except Exception:
        logger.exception("payg reconcile failed")


async def run_auto_order_purge() -> None:
    """Hourly: delete the order and payment rows each shop chose for automatic deletion."""
    async with SessionLocal() as session:
        try:
            from app.services.order_purge import auto_purge_all_shops

            total = await auto_purge_all_shops(session)
            if total:
                logger.info("automatic order purge deleted=%s", total)
        except Exception:
            logger.exception("automatic order purge failed")


async def run_pending_order_expiry() -> None:
    """Every 30 minutes: cancel unpaid orders past the expiry each shop switched on (off by default)."""
    async with SessionLocal() as session:
        try:
            from app.services.pending_order_expiry import expire_all_shops

            total = await expire_all_shops(session)
            if total:
                logger.info("pending order expiry cancelled=%s", total)
        except Exception:
            logger.exception("pending order expiry failed")


async def run_unpaid_order_reminder() -> None:
    """Every 15 minutes: queue one reminder for purchases left unpaid in the shops that switched it on."""
    async with SessionLocal() as session:
        try:
            from app.services.unpaid_order_reminder import remind_all_shops

            total = await remind_all_shops(session)
            if total:
                logger.info("unpaid order reminders queued=%s", total)
        except Exception:
            logger.exception("unpaid order reminder failed")


async def run_scheduled_receipt_approvals() -> None:
    """Every minute: approve card receipts nobody reviewed within their shop's chosen time."""
    async with SessionLocal() as session:
        try:
            from app.bot import create_bot
            from app.services.reseller_bots import open_notify_bot_for_reseller
            from app.services.scheduled_approval import approve_due_receipts
            from app.services.users import get_all_settings

            async def settings_for(shop_id: int | None) -> dict[str, str]:
                return await get_all_settings(session, reseller_id=shop_id)

            async def open_bot(shop_id: int | None):
                if shop_id is None:
                    return create_bot(), True
                return await open_notify_bot_for_reseller(session, shop_id)

            approved = await approve_due_receipts(session, settings_for=settings_for, open_bot=open_bot)
            if approved:
                logger.info("scheduled receipt approval approved=%s", approved)
        except Exception:
            logger.exception("scheduled receipt approval failed")


async def run_crypto_rate_refresh() -> None:
    """Every minute: read the API rates of each shop whose crypto asset rules use one."""
    from app.services.crypto_rate_fetch import api_rate_scopes, refresh_api_rates
    from app.services.users import get_all_settings

    # Settings are read first and the session closed, so no transaction stays open while the APIs answer.
    async with SessionLocal() as session:
        try:
            scopes = await api_rate_scopes(session)
            settings = {scope: await get_all_settings(session, reseller_id=scope) for scope in scopes}
        except Exception:
            logger.exception("crypto rate refresh failed")
            return
    if not settings:
        return

    async def settings_for(shop_id: int | None) -> dict[str, str]:
        return settings[shop_id]

    try:
        await refresh_api_rates(settings_for, list(settings))
    except Exception:
        logger.exception("crypto rate refresh failed")


async def run_scheduled_backup() -> None:
    """Nightly backup + archive validation when enabled."""
    from app.services.backup_schedule import run_nightly_backup

    async with SessionLocal() as session:
        try:
            await run_nightly_backup(session, datetime.now(timezone.utc))
        except Exception:
            logger.exception("scheduled backup failed")


async def run_admin_daily_report(bot: Bot, *, now: datetime | None = None) -> None:
    """Send nightly ops summary to platform admins and opted-in shops."""
    now = now or datetime.now(timezone.utc)
    try:
        async with SessionLocal() as session:
            await deliver_daily_reports(session, bot, now=now)
    except Exception:
        logger.exception("daily report delivery failed")
    # Same hour and recipients: on the first of a month, last month's finance workbook follows.
    try:
        async with SessionLocal() as session:
            await deliver_monthly_reports(session, bot, now=now)
    except Exception:
        logger.exception("monthly report delivery failed")


async def run_pg_admin_subscription_tick() -> None:
    """Expire due PG-admin subscriptions (reseller + pg_staff shared clock)."""
    try:
        async with SessionLocal() as session:
            from app.services.billing_suspend import finish_pending_suspensions
            from app.services.package_schedule import apply_due_changes
            from app.services.pg_admin_subscription import run_subscription_expiry_tick

            # First: a period that starts now must not be closed as an ended one.
            moved = await apply_due_changes(session)
            if any(moved.values()):
                logger.info("packages chosen for the next period: %s", moved)
            stats = await run_subscription_expiry_tick(session)
            await finish_pending_suspensions(session)
            if stats.get("expired") or stats.get("warned") or stats.get("errors"):
                logger.info("pg admin subscription tick: %s", stats)
    except Exception:
        logger.exception("pg admin subscription tick failed")


async def run_service_automation_tick(bot: Bot) -> None:
    from app.db.models import ServiceAutomation
    from app.services.reseller_bots import open_notify_bot_for_reseller
    from app.services.service_automation import process_service_automation

    last_id = 0
    unreachable_shops: set[int] = set()
    while True:
        async with SessionLocal() as session:
            rows = (await session.execute(
                select(ServiceAutomation.service_id, ServiceAutomation.shop_id)
                .where(
                    ServiceAutomation.service_id > last_id,
                    or_(
                        ServiceAutomation.renew_enabled.is_(True),
                        ServiceAutomation.duration_enabled.is_(True),
                        ServiceAutomation.volume_enabled.is_(True),
                        ServiceAutomation.pending_order_id.is_not(None),
                    ),
                ).order_by(ServiceAutomation.service_id).limit(100)
            )).all()
        if not rows:
            return
        for service_id, shop_id in rows:
            last_id = service_id
            async with SessionLocal() as session:
                send_bot, should_close = bot, False
                try:
                    if shop_id:
                        send_bot, should_close = await open_notify_bot_for_reseller(session, shop_id)
                        if send_bot is None:
                            if shop_id not in unreachable_shops:
                                unreachable_shops.add(shop_id)
                                logger.warning("service automation skipped: shop %s has no bot token", shop_id)
                            continue
                    await process_service_automation(session, service_id, send_bot)
                except Exception:
                    logger.exception("service automation tick failed service=%s", service_id)
                finally:
                    if should_close and send_bot is not None:
                        await send_bot.session.close()


async def run_service_reservation_tick(bot: Bot) -> None:
    """Apply, follow or refund each open service reservation; one bad row never stops the batch."""
    from app.services.reseller_bots import open_notify_bot_for_reseller
    from app.services.service_reservation_runner import open_reservation_ids, process_reservation

    last_id = 0
    unreachable_shops: set[int] = set()
    while True:
        async with SessionLocal() as session:
            rows = await open_reservation_ids(session, after_id=last_id)
        if not rows:
            return
        for reservation_id, shop_id in rows:
            last_id = reservation_id
            async with SessionLocal() as session:
                send_bot, should_close = bot, False
                try:
                    if shop_id:
                        send_bot, should_close = await open_notify_bot_for_reseller(session, shop_id)
                        if send_bot is None:
                            if shop_id not in unreachable_shops:
                                unreachable_shops.add(shop_id)
                                logger.warning("service reservations skipped: shop %s has no bot token", shop_id)
                            continue
                    await process_reservation(session, reservation_id, send_bot)
                except Exception:
                    logger.exception("service reservation tick failed reservation=%s", reservation_id)
                finally:
                    if should_close and send_bot is not None:
                        await send_bot.session.close()


async def run_targeted_campaigns_tick(bot: Bot) -> None:
    from app.db.models import TargetedCampaign
    from app.services.campaigns import process_campaign
    from app.services.catalog_discounts import pause_expired_announcements
    from app.services.reseller_bots import open_notify_bot_for_reseller

    async with SessionLocal() as session:
        await pause_expired_announcements(session)
    last_id = 0
    while True:
        async with SessionLocal() as session:
            rows = (await session.execute(select(TargetedCampaign.id, TargetedCampaign.reseller_id).where(
                TargetedCampaign.id > last_id, TargetedCampaign.status == "running",
            ).order_by(TargetedCampaign.id).limit(50))).all()
        if not rows:
            return
        for campaign_id, shop_id in rows:
            last_id = campaign_id
            async with SessionLocal() as session:
                send_bot, should_close = bot, False
                try:
                    if shop_id:
                        send_bot, should_close = await open_notify_bot_for_reseller(session, shop_id)
                        if send_bot is None:
                            continue
                    await process_campaign(session, campaign_id, send_bot)
                except Exception:
                    logger.exception("campaign batch failed campaign=%s", campaign_id)
                finally:
                    if should_close and send_bot is not None:
                        await send_bot.session.close()


async def run_broadcast_tick(bot: Bot) -> None:
    """Send owner broadcasts a step at a time; the platform bot only reaches platform customers."""
    from app.services.broadcast_changes import run_change_worker
    from app.services.broadcast_queue import TICK_BUDGET_SECONDS, run_broadcast_worker

    # A message being taken back goes first; both share one tick, so together they stay under Telegram's rate.
    started = time.monotonic()
    await run_change_worker(SessionLocal, bot)
    await run_broadcast_worker(SessionLocal, bot, budget_seconds=TICK_BUDGET_SECONDS - (time.monotonic() - started))


async def run_first_connect_tick() -> None:
    """Queue the congratulation for customers whose on-hold service has just connected for the first time."""
    async with SessionLocal() as session:
        try:
            await run_first_connect_watch(session, get_pg())
        except Exception:
            logger.exception("first-connect tick failed")


async def run_first_use_nudge_tick(bot: Bot) -> None:
    """Message customers whose new service has not carried any traffic after a day."""
    from app.services.first_use_nudge import run_first_use_check

    async with SessionLocal() as session:
        profiles = (
            await session.execute(
                select(ResellerProfile.user_id, ResellerProfile.id).where(
                    ResellerProfile.is_active.is_(True), ResellerProfile.bot_token.is_not(None)
                )
            )
        ).all()
        profile_by_user = {int(user_id): int(profile_id) for user_id, profile_id in profiles if user_id is not None}
        try:
            await run_first_use_check(
                session, get_pg(), lambda shop_id: _resolve_send_bot(bot, shop_id, profile_by_user)
            )
        except Exception:
            logger.exception("first-use nudge tick failed")


async def _recover_stuck_settlements(channel: str) -> None:
    """Finish or reopen the settlements of ``channel`` that a crash left in SETTLING."""
    from app.services.payment_settlement import recover_stuck_psp_settlements

    async with SessionLocal() as session:
        try:
            n = await recover_stuck_psp_settlements(session, channel=channel)
            if n:
                logger.info("%s stuck settlements recovered=%s", channel, n)
        except Exception:
            logger.exception("%s stuck settlement recovery failed", channel)


async def run_bbc_settlement_poll() -> None:
    """Re-read open «بزن به کارت» orders (the callback's backup and the late-payment check)
    and finish settlements a crash left half-settled."""
    from app.services.bbc_settlement import CHANNEL_BBC, poll_bbc_settlements

    async with SessionLocal() as session:
        try:
            n = await poll_bbc_settlements(session)
            if n:
                logger.info("bbc settlement poll settled=%s", n)
        except Exception:
            logger.exception("bbc settlement poll failed")
    await _recover_stuck_settlements(CHANNEL_BBC)


async def run_cardpay_settlement_poll() -> None:
    """Re-read open CardPay payments (its webhooks are not reliable) and finish crashed settles."""
    from app.services.cardpay_settlement import CHANNEL_CARDPAY, poll_cardpay_settlements

    async with SessionLocal() as session:
        try:
            n = await poll_cardpay_settlements(session)
            if n:
                logger.info("cardpay settlement poll settled=%s", n)
        except Exception:
            logger.exception("cardpay settlement poll failed")
    await _recover_stuck_settlements(CHANNEL_CARDPAY)


async def run_psp_settlement_poll() -> None:
    """Re-verify open SunPay/Zarinpal settlements when the browser never returns,
    and finish settlements a crash left half-settled."""
    from app.services.payment_settlement import CHANNEL_PSP, poll_psp_settlements

    async with SessionLocal() as session:
        try:
            n = await poll_psp_settlements(session, session_factory=SessionLocal)
            if n:
                logger.info("psp settlement poll settled=%s", n)
        except Exception:
            logger.exception("psp settlement poll failed")
    await _recover_stuck_settlements(CHANNEL_PSP)


BOT_PHOTO_FIRST_RUN_MINUTES = 2


def _add_job(func: Callable[..., Awaitable[Any]], trigger: str, *, id: str, **options: Any) -> None:
    """Register a job whose errors, even ones it catches and logs, count against it in job_metrics."""
    tracked = tracked_job(id, func)
    interval = timedelta(hours=options.get("hours", 0))
    scheduler.add_job(recorded(id, tracked, SessionLocal) if interval >= SLOW_INTERVAL else tracked, trigger, id=id, **options)


def start_background_scheduler() -> None:
    """Run financial and maintenance jobs as soon as the database is ready."""
    jobs = (
        ("billing_tick", run_reseller_billing_tick, {"minutes": 1}, 120),
        # Prices the owner or a parent representative changed; three small queries when nothing did.
        ("payg_rate_notices", run_payg_rate_notices, {"minutes": 1}, 120),
        ("credit_cycle", run_credit_cycle_job, {"hours": 1}, 3600),
        ("cashback_mature", run_cashback_mature_job, {"minutes": 5}, 300),
        ("referral_reward_mature", run_referral_reward_job, {"minutes": 5}, 300),
        ("reward_grants", run_reward_grant_job, {"minutes": 5}, 300),
        # Finishes rewards and reversals that failed right after their sale; one indexed query when none is due.
        ("reward_followups", run_reward_followups, {"minutes": 5}, 300),
        # Idempotent per lapse and bounded per shop, so a restart that runs it again is harmless.
        ("coupon_win_back", run_coupon_winback_job, {"hours": 6}, 3600),
        ("pg_admin_subscription", run_pg_admin_subscription_tick, {"minutes": 5}, 300),
        ("order_purge", run_auto_order_purge, {"hours": 1}, 3600),
        # Off by default; one query per shop that switched it on.
        ("pending_order_expiry", run_pending_order_expiry, {"minutes": 30}, 1800),
        # Off until a shop sets its hours; one query per shop that did.
        ("unpaid_order_reminder", run_unpaid_order_reminder, {"minutes": 15}, 900),
        ("scheduled_receipt_approval", run_scheduled_receipt_approvals, {"seconds": 60}, 90),
        ("crypto_rate_refresh", run_crypto_rate_refresh, {"seconds": 60}, 90),
        ("scheduled_backup", run_scheduled_backup, {"minutes": 30}, 3600),
        ("connection_status", run_connection_status, {"seconds": 60}, 60),
        ("pg_link_watchdog", run_pg_link_watchdog, {"seconds": 60}, 60),
        # One node-list read per run; nothing at all while its switch is off.
        ("pg_node_alerts", run_pg_node_alerts, {"seconds": 60}, 60),
        ("bbc_settlement_poll", run_bbc_settlement_poll, {"seconds": 45}, 90),
        ("cardpay_settlement_poll", run_cardpay_settlement_poll, {"seconds": 30}, 60),
        ("psp_settlement_poll", run_psp_settlement_poll, {"seconds": 45}, 90),
        # Cheap when idle (one indexed query); probes the panel only when a retry is due.
        ("paid_order_recovery", run_paid_order_recovery, {"minutes": 1}, 120),
        # Ticks often; each shop is recounted on the period set in volume_external_sync_minutes.
        ("volume_external_sync", run_volume_external_sync, {"minutes": 1}, 120),
        # Conversation steps nobody continued for a week.
        ("bot_state_purge", run_bot_state_purge, {"hours": 24}, 3600),
        ("chat_message_purge", run_chat_message_purge, {"hours": 1}, 3600),
        # Subscriptions left by removed panel admins; deletes only after the panel answers 404.
        ("admin_subscription_cleanup", run_admin_subscription_cleanup, {"hours": 24}, 3600),
        # Account holds still turning panel users off or back on; one indexed query when none is open.
        ("account_holds", run_account_holds, {"minutes": 1}, 120),
        # Panel users of representatives moved from another bot; one small query when none waits.
        ("shop_handover", run_shop_handover_job, {"minutes": 1}, 120),
        # Approval and bots of representatives moved from another bot; two small queries when none waits.
        ("shop_connect", run_shop_connect_job, {"minutes": 1}, 120),
        # A representative's removal cut off by a restart; one small query when there is none.
        ("shop_closing", run_shop_closing_job, {"minutes": 1}, 120),
        # Unconfirmed limits of representative families, and sub-representatives of stopped representatives.
        ("representative_families", run_representative_families, {"minutes": 2}, 240),
        # Roles and groups of sub-representatives after their representative got a narrower one; two panel reads.
        ("representative_roles", run_representative_roles, {"minutes": 10}, 600),
        ("service_cleanup", run_service_cleanup, {"minutes": 30}, 1800),
        # Resumes frozen services at their deadline and retries unfinished panel steps; needs no bot.
        ("service_freezes", run_service_freezes, {"minutes": 1}, 120),
        # Staff service holds still turning a panel user off or back on; one indexed query when none is due.
        ("service_holds", run_service_holds, {"minutes": 1}, 120),
        # Rotates the old owner's subscription link when it failed at acceptance; needs no bot.
        ("service_transfers", run_service_transfers, {"minutes": 1}, 120),
        # Reads the panel for customer link changes whose answer was lost; never revokes again.
        ("service_link_resets", run_service_link_resets, {"minutes": 2}, 240),
        # Watches on-hold services for their first connection; queues the notice, so it needs no bot.
        ("first_connect", run_first_connect_tick, {"minutes": FIRST_CONNECT_CHECK_MINUTES}, 300),
        # Caches each service's connection and period usage for audience segments; batched panel reads, no bot.
        ("service_activity", run_service_activity, {"minutes": ACTIVITY_SWEEP_MINUTES}, 1800),
        # Remembers the names of the panel's groups for the review after a restore; two small panel reads, no bot.
        ("panel_link_names", run_panel_link_names, {"minutes": NAMES_REFRESH_MINUTES}, 1800),
        # Bulk changes of panel users, a few steps per run; one query when no change is open.
        ("pg_bulk_changes", run_pg_bulk_changes, {"seconds": 10}, 60),
        # Timed quick switches; one indexed query when nothing is due.
        ("switch_reverts", run_switch_reverts, {"minutes": 1}, 120),
        # Renews the panel certificate when it is within 30 days of expiry; idle otherwise.
        ("ssl_renewal", run_ssl_renewal, {"hours": SSL_CHECK_HOURS}, 3600),
    )
    for job_id, func, interval, grace in jobs:
        if scheduler.get_job(job_id) is None:
            _add_job(
                func,
                "interval",
                id=job_id,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=grace,
                **interval,
            )
    if scheduler.get_job(REVIEW_JOB) is None:
        # Runs at once: after a restore nothing else works until it has compared both sides.
        _add_job(
            run_restore_review, "interval", minutes=1, id=REVIEW_JOB,
            next_run_time=datetime.now(timezone.utc), max_instances=1, coalesce=True, misfire_grace_time=120,
        )
    if scheduler.get_job("bot_profile_photo") is None:
        # Every 6 hours, but the first copy soon after start so a new logo shows the same day.
        _add_job(
            run_bot_profile_photo_sync, "interval", hours=6, id="bot_profile_photo",
            next_run_time=datetime.now(timezone.utc) + timedelta(minutes=BOT_PHOTO_FIRST_RUN_MINUTES),
            max_instances=1, coalesce=True, misfire_grace_time=3600,
        )
    if scheduler.get_job("user_photo_prune") is None:
        _add_job(
            run_user_photo_prune, "interval", hours=24, id="user_photo_prune",
            max_instances=1, coalesce=True, misfire_grace_time=3600,
        )
    if not scheduler.running:
        install_job_error_handler()
        scheduler.start()
        register_job_runner(_run_job_now)
        register_job_interval_setter(_set_job_interval)
        logger.info("Background scheduler started")


def _run_job_now(job_id: str) -> bool:
    """Move a registered job's next run to now (``coalesce`` and ``max_instances=1`` still apply)."""
    job = scheduler.get_job(job_id)
    if job is None:
        return False
    job.modify(next_run_time=datetime.now(timezone.utc))
    return True


# A job's own interval, kept from before lite mode first changed it.
_normal_intervals: dict[str, int] = {}


def _set_job_interval(job_id: str, seconds: int | None) -> bool:
    """Run a job every ``seconds`` but never more often than its own interval; None puts its own interval back."""
    job = scheduler.get_job(job_id)
    if job is None or not isinstance(job.trigger, IntervalTrigger):
        return False
    current = int(job.trigger.interval.total_seconds())
    normal = _normal_intervals.setdefault(job_id, current)
    target = normal if seconds is None else max(int(seconds), normal)
    if target != current:
        job.reschedule("interval", seconds=target)
    return True


async def run_catch_up() -> None:
    """Called once after start: slow jobs continue from their last run instead of waiting a full interval."""
    try:
        async with SessionLocal() as session:
            last_runs = await load_last_runs(session)
    except Exception:  # noqa: BLE001 - the jobs keep their normal timers
        logger.warning("last job runs unreadable at start", exc_info=True)
        return
    intervals = {
        job.id: job.trigger.interval
        for job in scheduler.get_jobs()
        if isinstance(job.trigger, IntervalTrigger) and job.trigger.interval >= SLOW_INTERVAL
        and job.id != "bot_profile_photo"  # already runs soon after start
    }
    for job_id, run_at in catch_up_times(intervals, last_runs, now=datetime.now(timezone.utc)).items():
        scheduler.modify_job(job_id, next_run_time=run_at)


async def run_lite_mode_apply() -> None:
    """Called after each scheduler start: space the jobs out again when the owner left lite mode on."""
    try:
        async with SessionLocal() as session:
            enabled = await lite_mode_on(session)
    except Exception:  # noqa: BLE001 - jobs keep their own timers when the switch cannot be read
        logger.warning("lite mode: saved switch unreadable at start", exc_info=True)
        return
    if enabled:
        logger.info("lite mode applied jobs=%s", apply_lite_mode(True))


def start_scheduler(bot: Bot) -> None:
    """Attach notification jobs after the bot connects to Telegram."""
    start_background_scheduler()
    _add_job(
        run_cancellation_notifications, "interval", seconds=10, args=[bot], id="cancellation_notifications",
        max_instances=1, coalesce=True, misfire_grace_time=60, replace_existing=True,
    )
    _add_job(
        run_customer_notices, "interval", seconds=10, args=[bot], id="customer_notices",
        max_instances=1, coalesce=True, misfire_grace_time=60, replace_existing=True,
    )
    _add_job(
        run_outage_alerts, "interval", seconds=30, args=[bot], id="outage_alerts",
        max_instances=1, coalesce=True, misfire_grace_time=120, replace_existing=True,
    )
    _add_job(
        run_panel_alert_notifications, "interval", minutes=5, args=[bot], id="panel_alert_notifications",
        max_instances=1, coalesce=True, misfire_grace_time=300, replace_existing=True,
    )
    # Off until a shop sets ticket_reminder_hours; two indexed queries when nothing is due.
    _add_job(
        run_ticket_reminders, "interval", minutes=10, args=[bot], id="ticket_reminders",
        max_instances=1, coalesce=True, misfire_grace_time=600, replace_existing=True,
    )
    # Off until a desk sets ticket_auto_close_days; two small queries when nothing is due.
    _add_job(
        run_ticket_auto_close, "interval", minutes=30, args=[bot], id="ticket_auto_close",
        max_instances=1, coalesce=True, misfire_grace_time=1800, replace_existing=True,
    )
    _add_job(
        run_targeted_campaigns_tick, "interval", minutes=1, args=[bot], id="targeted_campaigns",
        max_instances=1, coalesce=True, misfire_grace_time=120, replace_existing=True,
    )
    _add_job(
        run_broadcast_tick, "interval", minutes=1, args=[bot], id="broadcast",
        max_instances=1, coalesce=True, misfire_grace_time=120, replace_existing=True,
    )
    _add_job(
        run_channel_posts_tick, "interval", minutes=CHANNEL_POSTS_CHECK_MINUTES, args=[bot], id="channel_posts",
        max_instances=1, coalesce=True, misfire_grace_time=120, replace_existing=True,
    )
    _add_job(
        run_first_use_nudge_tick, "interval", minutes=FIRST_USE_CHECK_MINUTES, args=[bot], id="first_use_nudge",
        max_instances=1, coalesce=True, misfire_grace_time=1800, replace_existing=True,
    )
    _add_job(
        run_service_automation_tick,
        "interval", minutes=1, args=[bot], id="service_automation",
        max_instances=1, coalesce=True, misfire_grace_time=120,
        replace_existing=True,
    )
    _add_job(
        run_service_reservation_tick,
        "interval", minutes=1, args=[bot], id="service_reservations",
        max_instances=1, coalesce=True, misfire_grace_time=120,
        replace_existing=True,
    )
    _add_job(
        check_expiring_services,
        "interval",
        hours=ALERT_CHECK_INTERVAL_HOURS,
        args=[bot],
        id="expiry",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
        replace_existing=True,
    )
    _add_job(
        run_admin_daily_report,
        "interval",
        minutes=30,
        args=[bot],
        id="admin_daily_report",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
        replace_existing=True,
    )
    _add_job(
        run_webhook_watch, "interval", minutes=WEBHOOK_CHECK_MINUTES, args=[bot], id="webhook_watch",
        max_instances=1, coalesce=True, misfire_grace_time=600, replace_existing=True,
    )
    _add_job(
        run_start_watch, "interval", minutes=START_WATCH_CHECK_MINUTES, args=[bot], id="start_watch",
        max_instances=1, coalesce=True, misfire_grace_time=300, replace_existing=True,
    )
    # One indexed query when nothing is stale; closes receipts no staff decision can still change.
    _add_job(
        run_stale_receipt_sweep, "interval", minutes=STALE_RECEIPT_MINUTES, args=[bot], id="stale_receipts",
        max_instances=1, coalesce=True, misfire_grace_time=600, replace_existing=True,
    )
    # One indexed query when no delegated receipt is waiting, which is always so without an external verifier.
    _add_job(
        run_verifier_handoff, "interval", minutes=HANDOFF_CHECK_MINUTES, args=[bot], id="verifier_handoff",
        max_instances=1, coalesce=True, misfire_grace_time=60, replace_existing=True,
    )
    logger.info("Telegram scheduler jobs attached")


def stop_scheduler() -> None:
    register_job_runner(None)
    register_job_interval_setter(None)
    if scheduler.running:
        scheduler.shutdown(wait=False)
