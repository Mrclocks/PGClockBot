#!/usr/bin/env python3
"""Prepare a checkout of PGClockBot to serve the web panel with the same sample data every time.

Used by ``scripts/ui_regression.sh`` to screenshot two versions of the panel under identical
conditions. Run it with the checkout under test first on PYTHONPATH and its directory as the
working directory: the app's DATA_DIR and ``.env`` are that checkout's, never this repository's.

It writes the checkout's ``.env`` (fake bot token, the local fake panel, fixed secrets), the web
admin login and the setup-complete flag, upgrades the given empty database to head and inserts a
fixed set of users, shops, plans, orders, payments, services and tickets with fixed timestamps.
Nothing here is a real credential; the database must be a throwaway one.

Usage (from scripts/ui_regression.sh):
    DATABASE_URL=postgresql+asyncpg://... PYTHONPATH=<checkout> python scripts/ui_fixture.py <checkout> <port>
"""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

ADMIN_USER = "uiadmin"
ADMIN_PASSWORD = "Ui-Regression-Only-9f3c2b"
ADMIN_TELEGRAM_ID = 700000001
# Shaped like a Telegram token so setup counts as complete; Telegram rejects it, so the bot stays offline.
FAKE_BOT_TOKEN = "700000999:AAFakeTokenForUiRegressionOnly0000000"
# scripts/ui_fake_panel.py answers here; see there why a refused port is not good enough.
DEFAULT_PANEL_URL = "http://127.0.0.1:9319"
FIXED_SECRET = "ui-regression-fixed-secret-0123456789abcdef"
EPOCH = datetime(2026, 1, 10, 9, 30, tzinfo=timezone.utc)


def write_env(checkout: Path, port: int, database_url: str) -> None:
    lines = {
        "BOT_TOKEN": FAKE_BOT_TOKEN,
        "BOT_USERNAME": "ui_regression_bot",
        "ADMIN_IDS": str(ADMIN_TELEGRAM_ID),
        "DATABASE_URL": database_url,
        "PG_BASE_URL": os.environ.get("UI_FAKE_PANEL_URL", DEFAULT_PANEL_URL),
        "PG_USERNAME": "ui-regression",
        "PG_PASSWORD": "ui-regression",
        "WEB_HOST": "127.0.0.1",
        "WEB_PORT": str(port),
        "WEB_SECRET": FIXED_SECRET,
        "WEBHOOK_SECRET_TOKEN": FIXED_SECRET,
        "WEBHOOK_URL": "",
        "PUBLIC_BASE_URL": "",
        "UPDATE_CHANNEL": "main",
    }
    (checkout / ".env").write_text("".join(f'{key}="{value}"\n' for key, value in lines.items()), encoding="utf-8")


def at(days: int, hours: int = 0) -> datetime:
    return EPOCH + timedelta(days=days, hours=hours)


def sample_rows() -> list[object]:
    from app.db.models import (
        BotUser,
        Order,
        Payment,
        Plan,
        ResellerProfile,
        Ticket,
        TicketMessage,
        UserService,
    )

    gb = 1024**3
    rows: list[object] = [
        BotUser(id=1, telegram_id=ADMIN_TELEGRAM_ID, username="owner", full_name="مدیر نمونه", role="admin",
                referral_code="UIADMIN1", created_at=at(-60)),
        BotUser(id=2, telegram_id=700000002, username="shop_one", full_name="فروشگاه نمونه", role="reseller",
                referral_code="UISHOP01", created_at=at(-50)),
    ]
    rows += [
        BotUser(id=10 + n, telegram_id=700000100 + n, username=f"customer{n}", full_name=f"مشتری {n}",
                role="user", referral_code=f"UICUST{n:02d}", wallet_balance=n * 25_000,
                reseller_id=2 if n % 3 == 0 else None, is_blocked=n in (2, 7), created_at=at(-40 + n))
        for n in range(1, 9)
    ]
    rows.append(ResellerProfile(id=1, user_id=2, is_active=True, allow_pg_panel_access=False,
                                allow_volume_oversell=False))
    plan_flags = dict(carry_remaining_quota=False, carry_remaining_volume=False, carry_remaining_time=False,
                      allow_buy_extra=False, extra_gb_price=0, extra_month_price=0)
    rows += [
        Plan(id=1, name="پلن یک‌ماهه ۳۰ گیگ", price=150_000, duration_days=30, data_limit_gb=30, is_active=True,
             sort_order=1, **plan_flags),
        Plan(id=2, name="پلن سه‌ماهه ۱۰۰ گیگ", price=390_000, duration_days=90, data_limit_gb=100, is_active=True,
             sort_order=2, **plan_flags),
        Plan(id=3, name="پلن غیرفعال", price=90_000, duration_days=30, data_limit_gb=10, is_active=False,
             sort_order=3, **plan_flags),
    ]
    statuses = ["delivered", "awaiting_approval", "rejected", "delivered", "cancelled", "paid"]
    for n, status in enumerate(statuses, start=1):
        user_id = 10 + n
        rows.append(Order(id=n, user_id=user_id, plan_id=1 + n % 2, amount=150_000 * (1 + n % 2), status=status,
                          created_at=at(-20 + n), updated_at=at(-20 + n, 1)))
        payment_status = {"delivered": "approved", "paid": "approved", "rejected": "rejected"}.get(status, "pending")
        rows.append(Payment(id=n, order_id=n, user_id=user_id, amount=150_000 * (1 + n % 2), method="card",
                            status=payment_status, created_at=at(-20 + n)))
    for n in range(1, 5):
        rows.append(UserService(id=n, bot_user_id=10 + n, plan_id=1, pg_user_id=500 + n, pg_username=f"svc_user_{n}",
                                shop_needs_review=False, created_at=at(-18 + n),
                                quota_data_limit_bytes=30 * gb, quota_expire_at=at(20 + n),
                                shop_id=2 if n == 3 else None))
    rows.append(Ticket(id=1, user_id=11, subject="مشکل اتصال", status="open", created_at=at(-3), updated_at=at(-3, 2)))
    rows.append(TicketMessage(id=1, ticket_id=1, sender_id=11, body="سلام، سرویسم وصل نمی‌شود.", created_at=at(-3)))
    return rows


def list_rows() -> list[object]:
    """One or two rows for every other list, so that no list is only ever checked empty."""
    from app.db.models import (
        BotUser,
        BroadcastLog,
        CashbackRule,
        ChannelPost,
        ChargeCode,
        CustomerTrustEvent,
        DepositRecord,
        DiscountRule,
        Order,
        OutageIncident,
        OutageReport,
        Plan,
        PointsTransaction,
        RandomDiscount,
        ReceiptVerifier,
        ResellerApplication,
        ResellerBillingTransaction,
        PlanCategory,
        ResellerPlan,
        ResellerProfile,
        RewardGrant,
        ServiceHold,
        ShopChannel,
        ShopStaffAction,
        UserService,
    )

    from app.services.secret_box import encrypt_secret
    from app.services.web_auth import hash_password

    password_hash = hash_password(ADMIN_PASSWORD)
    plan_flags = dict(carry_remaining_quota=False, carry_remaining_volume=False, carry_remaining_time=False,
                      allow_buy_extra=False, extra_gb_price=0, extra_month_price=0)
    rows: list[object] = [
        PlanCategory(id=40, name="نمایندگی ثابت", audience="resellers", button_style="success", is_active=True),
        ResellerPlan(id=90, name="نمایندگی برنزی", category_id=40, price=2_000_000, included_gb=500,
                     can_create_children=True, is_active=True),
        ResellerPlan(id=91, name="نمایندگی مصرفی", billing_mode="payg", price_per_gb=1000, is_active=True),
        BotUser(id=3, telegram_id=700000003, username="shop_payg", full_name="فروشگاه مصرفی", role="reseller",
                wallet_balance=180_000, referral_code="UISHOP02", created_at=at(-45)),
        ResellerProfile(id=2, user_id=3, plan_id=91, is_active=True, billing_mode="payg", pg_admin_username="shop_payg",
                        web_username="uishoppayg", web_password_hash=password_hash, setup_completed_at=at(-45),
                        allow_pg_panel_access=False, allow_volume_oversell=False),
        BotUser(id=4, telegram_id=700000004, username="shop_fixed", full_name="فروشگاه پلن ثابت", role="reseller",
                wallet_balance=900_000, referral_code="UISHOP03", created_at=at(-44)),
        ResellerProfile(id=3, user_id=4, plan_id=90, is_active=True, pg_admin_username="shop_fixed",
                        pg_admin_password_enc=encrypt_secret("ui-panel-password"),
                        web_username="uishopfixed", web_password_hash=password_hash, setup_completed_at=at(-44),
                        allow_pg_panel_access=False, allow_volume_oversell=False),
        ReceiptVerifier(shop_id=None, url="https://verifier.example.com/receipts", is_enabled=True, last_outcome="ok",
                        last_outcome_at=at(-1), token_encrypted=encrypt_secret("ui-regression-only-" + "0" * 32)),
        ReceiptVerifier(shop_id=3, url="https://a-very-long-name-of-a-service.example.com/receipts", last_outcome="unreachable",
                        last_outcome_at=at(-2), token_encrypted=encrypt_secret("ui-regression-only-" + "1" * 32)),
        ResellerPlan(id=92, name="نمایندگی نقره‌ای", price=3_000_000, included_gb=500, is_active=True),
        *(ResellerBillingTransaction(reseller_user_id=3, kind="usage", amount=-4_000 * n, bytes_delta=4 * n * 1024**3,
                                     rate_per_gb=1000, balance_after=180_000, idempotency_key=f"ui-fixture-usage-{n}",
                                     created_at=at(-1, n)) for n in range(1, 9)),
        ResellerApplication(id=1, user_id=15, plan_id=90, status="awaiting_approval", created_at=at(-2)),
        ResellerApplication(id=3, user_id=18, plan_id=91, status="awaiting_approval", created_at=at(-1)),
        ResellerApplication(id=2, user_id=16, plan_id=90, status="rejected", created_at=at(-9)),
        Plan(id=90, name="تست یک‌روزه", price=0, duration_days=1, data_limit_gb=1, is_active=True, is_trial=True,
             sort_order=9, **plan_flags),
        Plan(id=91, name="سه‌ماهه ویژه ۱۰۰ گیگ با پشتیبانی شبانه‌روزی", price=420_000, duration_days=90, data_limit_gb=100,
             is_active=True, sort_order=1, owner_reseller_id=4, **plan_flags),
        CustomerTrustEvent(user_id=13, kind="reject", delta=-40, title="رسید جعلی", actor="مدیر نمونه", created_at=at(-4)),
        CustomerTrustEvent(user_id=12, kind="reject", delta=-5, title="تصویر ناخوانا", actor="مدیر نمونه", created_at=at(-3)),
        OutageIncident(id=1, pg_host_id=1, host_name="آلمان ۱", status="open", opened_at=at(-1), last_report_at=at(-1, 5)),
        OutageReport(bot_user_id=11, pg_host_id=1, host_name="آلمان ۱", operator="mci", province="thr", created_at=at(-1)),
        OutageReport(bot_user_id=14, pg_host_id=1, host_name="آلمان ۱", operator="irancell", province="frs", created_at=at(-1, 5)),
        RandomDiscount(id=1, shop_key=0, title="تخفیف آخر هفته", mode="automatic", reduction_kind="percent", minimum=5,
                       maximum=20, window_minutes=60, request_key="ui-fixture-random"),
        CashbackRule(id=1, name="کش‌بک خرید اول", mode="percent", percent_bps=500, events="new", enabled=True),
        CashbackRule(id=2, name="کش‌بک تمدید", mode="percent", percent_bps=300, events="renew", enabled=False),
        DiscountRule(id=1, name="تخفیف مشتری قدیمی", mode="percent", percent_bps=1000, audience="all", events="new",
                     enabled=False),
        RewardGrant(user_id=12, source="referral_inviter", issue_key="ui-fixture-1", kind="volume", amount=5, status="pending",
                    available_at=at(-1), expires_at=at(30), created_at=at(-1)),
        RewardGrant(user_id=14, source="referral_inviter", issue_key="ui-fixture-2", kind="duration", amount=7, status="review",
                    available_at=at(-3), expires_at=at(30), created_at=at(-3)),
        DepositRecord(source="manual", amount=350_000, actor="مدیر نمونه", customer_label="خرید حضوری",
                      tracking_number="140512345", status="used", created_at=at(-2)),
        DepositRecord(source="manual", amount=150_000, actor="مدیر نمونه", status="review", created_at=at(-1)),
        ShopStaffAction(actor_kind="owner", actor_label="مدیر نمونه", action="customer_block", target_type="customer",
                        created_at=at(-1)),
        ServiceHold(service_id=2, user_id=12, pg_user_id=502, reason="استفادهٔ غیرمجاز", status="held", created_at=at(-2)),
        BroadcastLog(id=1, text="سرویس‌های آلمان به‌روز شد.", audience="all", status="done", total=40, ok_count=38,
                     fail_count=2, created_at=at(-6)),
        ShopChannel(id=1, chat_id=-1001234567890, title="کانال نمونه", username="sample_channel", status="active"),
        ChannelPost(id=1, channel_id=1, token="uifixture1", text="تخفیف این هفته", status="sent", created_at=at(-5)),
        PointsTransaction(user_id=11, amount=50, balance_after=50, tx_type="referral", description="دعوت دوست",
                          idempotency_key="ui-fixture-points", created_at=at(-5)),
        ChargeCode(id=1, code="WELCOME", kind="wallet", amount=50_000, is_active=True, created_at=at(-8)),
        ChargeCode(id=2, code="NOROOZ", kind="discount", percent=20, is_active=False, created_at=at(-30)),
    ]
    for n, user_id in enumerate((17, 18), start=1):
        rows.append(Order(id=90 + n, user_id=user_id, plan_id=90, amount=0, status="delivered", created_at=at(-6 - n)))
        rows.append(UserService(id=90 + n, bot_user_id=user_id, plan_id=90, pg_user_id=590 + n,
                                pg_username=f"trial_{n}", shop_needs_review=False, created_at=at(-6 - n)))
    return rows


async def add_family(session: AsyncSession) -> None:
    """A representative with a sub-representative and packages for it, so that their pages are not only checked empty."""
    from app.db.models import BotUser, ChildPackage, Order, PgAdminSubscription, PlanCategory, ResellerApplication, ResellerProfile, ResellerSetting, UserService
    from app.services.org_principals import create_principal, ensure_owner_principal
    from app.services.secret_box import encrypt_secret
    from app.services.web_auth import hash_password

    owner = await ensure_owner_principal(session)
    parent = await create_principal(
        session, parent_id=owner.id, depth=1, pg_username="shop_fixed", reseller_profile_id=3, bot_user_id=4,
    )
    rows = [
        PlanCategory(id=41, name="همکاری ماهانه", audience="children", owner_reseller_id=4, button_style="primary", is_active=True),
        ChildPackage(id=1, owner_shop_id=4, category_id=41, name="نقره‌ای", price=450_000, gb=50, users=20, duration_days=30),
        ChildPackage(id=2, owner_shop_id=4, name="طلایی با نام بلند برای دیدن شکستن خط در موبایل", price=1_250_000, gb=150,
                     is_active=False),
        PgAdminSubscription(pg_username="shop_fixed", plan_id=90, base_gb=500, started_at=at(-10)),
        BotUser(id=5, telegram_id=700000005, username="shop_child", full_name="زیرمجموعهٔ نمونه", role="reseller",
                referral_code="UISHOP04", created_at=at(-8)),
        ResellerProfile(id=4, user_id=5, is_active=True, pg_admin_username="shop_child", shares_parent_package=True,
                        pg_admin_password_enc=encrypt_secret("ui-panel-password"), web_username="uishopchild",
                        web_password_hash=hash_password(ADMIN_PASSWORD), setup_completed_at=at(-8),
                        allow_pg_panel_access=False, allow_volume_oversell=False),
        PgAdminSubscription(pg_username="shop_child", child_package_id=1, base_gb=50, base_users=20, carried_gb=10,
                            started_at=at(-8), renew_generation=1),
        BotUser(id=61, telegram_id=700000061, username="shiraz_net", full_name="خریدار نمونه", reseller_id=4,
                referral_code="UIBUY061", created_at=at(-6)),
        BotUser(id=62, telegram_id=700000062, full_name="فروشگاه با نام خیلی بلند برای دیدن شکستن خط در موبایل", reseller_id=4,
                referral_code="UIBUY062", created_at=at(-6)),
        UserService(id=95, bot_user_id=61, plan_id=1, pg_user_id=901, pg_username="ali_home", shop_id=4,
                    shop_needs_review=False, created_at=at(-5)),
        UserService(id=96, bot_user_id=61, plan_id=1, pg_user_id=903, pg_username="reza.office", shop_id=4,
                    shop_needs_review=False, created_at=at(-4)),
        Order(id=81, user_id=61, amount=450_000, status="paid", reseller_id=4, created_at=at(-1)),
        ResellerApplication(id=11, user_id=61, shop_id=4, child_package_id=1, agreed_name="نقره‌ای", agreed_gb=50, agreed_users=20,
                            agreed_days=30, status="awaiting_approval", requested_username="shiraz_shop", order_id=81,
                            last_error="حجم آزاد شما کم است.", created_at=at(-1)),
        ResellerApplication(id=12, user_id=62, shop_id=4, child_package_id=2, agreed_name="طلایی با نام بلند برای دیدن شکستن خط در موبایل",
                            agreed_gb=150, status="awaiting_approval", created_at=at(-2)),
        # Closed ones stay in the list below the open ones.
        ResellerApplication(id=8, user_id=61, shop_id=4, child_package_id=1, agreed_name="نقره‌ای", agreed_gb=50, agreed_users=20,
                            agreed_days=30, status="rejected", created_at=at(-20)),
        ResellerApplication(id=9, user_id=62, shop_id=4, child_package_id=1, agreed_name="نقره‌ای", agreed_gb=50, agreed_users=20,
                            agreed_days=30, status="cancelled", created_at=at(-12)),
        ResellerSetting(reseller_user_id=4, key="child_sales_on", value="1"),
    ]
    for row in rows:
        session.add(row)
        await session.flush()
    await create_principal(
        session, parent_id=parent.id, depth=2, pg_username="shop_child", reseller_profile_id=4, bot_user_id=5,
    )


async def seed() -> None:
    from sqlalchemy import text

    from app.db.session import SessionLocal, init_db
    from app.services.users import ensure_default_settings, set_settings_bulk

    await init_db()
    async with SessionLocal() as session:
        await ensure_default_settings(session)
        # Changed texts, a long name and an order: «پیش‌فرض» is drawn beside each.
        await set_settings_bulk(session, {
            "btn_shop": "خرید سرویس ویژه", "btn_wallet": "کیف پول من", "delivery_title": "سرویس شما آماده شد", "force_join_msg": "اول عضو شوید.",
            "screen_title_c_wallet": "کیف پول من", "loyalty_submenu_order": "loy_points,loy_referral", "menu_order": "wallet,shop,services",
        })
        session.add_all(sample_rows())
        await session.commit()
        # Most of these models name their parent by id only: one flush per row keeps the order written above.
        for row in list_rows():
            session.add(row)
            await session.flush()
        await add_family(session)
        await session.commit()
        # Rows were inserted with fixed ids: move each sequence past them so the app can add more.
        for table in ("bot_users", "reseller_profiles", "plans", "orders", "payments", "user_services", "tickets",
                      "ticket_messages", "reseller_plans", "reseller_applications", "cashback_rules", "discount_rules",
                      "random_discounts", "outage_incidents", "broadcast_logs", "shop_channels", "channel_posts",
                      "charge_codes", "plan_categories", "child_packages"):
            await session.execute(text(
                f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), (SELECT max(id) FROM {table}))"
            ))
        await session.commit()


def main() -> int:
    checkout, port = Path(sys.argv[1]).resolve(), int(sys.argv[2])
    database_url = os.environ["DATABASE_URL"]
    write_env(checkout, port, database_url)
    os.chdir(checkout)
    from app.services.setup_wizard import mark_setup_complete
    from app.services.web_auth import save_web_admin

    save_web_admin(ADMIN_USER, ADMIN_PASSWORD)
    mark_setup_complete()
    asyncio.run(seed())
    print(f"ui fixture ready in {checkout} (user {ADMIN_USER})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
