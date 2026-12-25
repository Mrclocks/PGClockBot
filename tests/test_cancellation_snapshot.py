"""A cancellation request records how the service was used, and staff see it in the bot and on the web panel."""

from __future__ import annotations

import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, ServiceCancellation, UserService
from app.services.cancellation_context import cancellation_detail_lines
from app.services.cancellation_notifications import _notice
from app.services.cancellation_snapshot import (
    CLIENT_MAX_LENGTH,
    clean_client,
    connection_facts,
    moment_label,
    snapshot_from_info,
    usage_label,
)
from tests.postgres_support import scoped_sync_engine
from tests.test_service_cancellation_settings import CUSTOMER, GB, OTHER, SHOP, FlowCase
from tests.test_update_owner_only import SHOP_SESSION, RoutesHarness

ROOT = Path(__file__).resolve().parents[1]
CLIENT = "v2rayNG/1.8.5"


def _panel_time(moment: datetime) -> str:
    """The panel's form: ISO time in UTC without an offset."""
    return moment.astimezone(timezone.utc).replace(tzinfo=None).isoformat()


class SnapshotParsingTests(unittest.TestCase):
    def test_panel_fields_are_read_and_naive_times_are_utc(self) -> None:
        snapshot = snapshot_from_info({
            "online_at": "2026-11-30T10:00:00", "sub_updated_at": "2026-11-29T08:30:00",
            "sub_last_user_agent": CLIENT, "used_traffic": 3 * GB, "data_limit": 10 * GB,
        })
        self.assertEqual(snapshot.last_online_at, datetime(2026, 11, 30, 10, tzinfo=timezone.utc))
        self.assertEqual(snapshot.sub_updated_at, datetime(2026, 11, 29, 8, 30, tzinfo=timezone.utc))
        self.assertEqual((snapshot.sub_client, snapshot.used_bytes, snapshot.data_limit_bytes), (CLIENT, 3 * GB, 10 * GB))

    def test_missing_or_malformed_fields_are_left_empty(self) -> None:
        snapshot = snapshot_from_info({
            "online_at": None, "sub_updated_at": "not a time", "sub_last_user_agent": 42,
            "used_traffic": True, "data_limit": -1,
        })
        self.assertEqual(
            (snapshot.last_online_at, snapshot.sub_updated_at, snapshot.sub_client, snapshot.used_bytes, snapshot.data_limit_bytes),
            (None, None, None, None, None),
        )

    def test_client_text_loses_control_characters_and_fits_the_column(self) -> None:
        self.assertEqual(clean_client("Hiddify\n\x00 <b>x</b>‮"), "Hiddify <b>x</b>")
        self.assertEqual(len(clean_client("a" * 1000)), CLIENT_MAX_LENGTH)
        self.assertIsNone(clean_client(" \n\t "))

    def test_labels_use_persian_digits_and_say_never_and_unlimited(self) -> None:
        now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
        self.assertEqual(moment_label(None, now), "هرگز")
        self.assertIn("۲ روز پیش", moment_label(now - timedelta(days=2, hours=3), now))
        self.assertIn("۵ ساعت پیش", moment_label(now - timedelta(hours=5), now))
        self.assertEqual(usage_label(3 * GB, 10 * GB), "۳ از ۱۰ گیگ (۳۰٪)")
        self.assertEqual(usage_label(3 * GB, 0), "۳ گیگ از نامحدود")
        self.assertEqual(usage_label(None, 10 * GB), "نامشخص")


class SnapshotFlowTests(FlowCase):
    async def notice_text(self, request_id: int) -> str:
        row = await self.session.get(ServiceCancellation, request_id)
        user = await self.session.get(BotUser, row.user_id)
        service = await self.session.get(UserService, row.service_id)
        return _notice(row, user, service, "month").text

    async def test_a_request_saves_the_connection_and_staff_see_it(self) -> None:
        online = self.now - timedelta(days=3)
        self.panel.info.update({
            "online_at": _panel_time(online), "sub_updated_at": _panel_time(self.now - timedelta(hours=2)),
            "sub_last_user_agent": CLIENT,
        })
        status = await self.request({})
        row = await self.session.get(ServiceCancellation, status["id"])
        self.assertIsNotNone(row.connection_read_at)
        self.assertEqual(int(row.last_online_at.timestamp()), int(online.timestamp()))
        self.assertEqual((row.sub_client, row.used_bytes, row.data_limit_bytes, row.prior_refunds), (CLIENT, 5 * GB, 10 * GB, 0))
        text_ = await self.notice_text(row.id)
        for expected in ("آخرین اتصال", "۳ روز پیش", "آخرین آپدیت لینک ساب", "۲ ساعت پیش", f"<code>{CLIENT}</code>", "(۵۰٪)"):
            self.assertIn(expected, text_)
        self.assertNotIn("لغو قبلی", text_)

    async def test_usage_is_of_the_current_period_after_a_renewal(self) -> None:
        service = await self.session.get(UserService, 10)
        service.period_used_baseline_bytes = 4 * GB
        await self.session.commit()
        status = await self.request({})
        row = await self.session.get(ServiceCancellation, status["id"])
        self.assertEqual((row.used_bytes, row.data_limit_bytes), (1 * GB, 6 * GB))

    async def test_a_service_never_connected_says_never(self) -> None:
        status = await self.request({})
        text_ = await self.notice_text(status["id"])
        self.assertIn("آخرین اتصال:</b> هرگز", text_)
        self.assertIn("کلاینت متصل:</b> نامشخص", text_)

    async def test_panel_down_records_the_request_and_says_the_connection_is_unknown(self) -> None:
        self.panel.down = True
        status = await self.request({})
        row = await self.session.get(ServiceCancellation, status["id"])
        self.assertIsNone(row.connection_read_at)
        self.assertIsNone(row.last_online_at)
        self.assertEqual(row.prior_refunds, 0)
        text_ = await self.notice_text(row.id)
        self.assertIn("پنل هنگام ثبت درخواست پاسخ نداد", text_)
        self.assertNotIn("آخرین اتصال", text_)

    async def test_hostile_client_text_is_escaped_in_the_staff_message(self) -> None:
        self.panel.info["sub_last_user_agent"] = '<a href="x">tap</a>\n<b>'
        status = await self.request({})
        text_ = await self.notice_text(status["id"])
        self.assertIn("&lt;a href=&quot;x&quot;&gt;tap&lt;/a&gt; &lt;b&gt;", text_)
        self.assertNotIn('<a href="x">', text_)

    async def _past_request(self, service_id: int, *, user_id: int, shop_id: int | None, status: str, days_ago: int) -> None:
        self.session.add(UserService(id=service_id, bot_user_id=user_id, plan_id=1, pg_user_id=service_id,
                                     pg_username=f"old{service_id}", shop_id=shop_id))
        await self.session.flush()
        self.session.add(ServiceCancellation(
            service_id=service_id, user_id=user_id, reseller_id=shop_id, reason="قبلی", pg_user_id=service_id,
            status=status, created_at=self.now - timedelta(days=days_ago),
        ))
        await self.session.commit()

    async def test_earlier_refunds_count_only_this_customer_in_this_shop_recently(self) -> None:
        await self._past_request(31, user_id=CUSTOMER, shop_id=None, status="approved", days_ago=10)
        await self._past_request(32, user_id=CUSTOMER, shop_id=None, status="approved", days_ago=40)
        await self._past_request(33, user_id=CUSTOMER, shop_id=None, status="approved", days_ago=120)
        await self._past_request(34, user_id=CUSTOMER, shop_id=None, status="rejected", days_ago=5)
        await self._past_request(35, user_id=CUSTOMER, shop_id=SHOP, status="approved", days_ago=5)
        await self._past_request(36, user_id=OTHER, shop_id=None, status="approved", days_ago=5)
        platform = await self.request({})
        shop = await self.request({}, service_id=20, shop_id=SHOP)
        self.assertEqual((await self.session.get(ServiceCancellation, platform["id"])).prior_refunds, 2)
        self.assertEqual((await self.session.get(ServiceCancellation, shop["id"])).prior_refunds, 1)
        self.assertIn("لغو قبلی:</b> ۲ بار در ۹۰ روز اخیر", await self.notice_text(platform["id"]))

    async def test_a_request_made_before_the_snapshot_keeps_its_old_message(self) -> None:
        await self._past_request(31, user_id=CUSTOMER, shop_id=None, status="pending", days_ago=1)
        row = (await self.session.scalars(sa.select(ServiceCancellation))).one()
        self.assertEqual(connection_facts(row, now=self.now), [])
        self.assertNotIn("اتصال", cancellation_detail_lines(row, None, None, None, currency="تومان"))


class CancellationsPageTests(RoutesHarness):
    """The «لغو سرویس» tab of the finance page shows a shop its own requests with the saved connection."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        now = datetime.now(timezone.utc)
        async with async_sessionmaker(self.engine, expire_on_commit=False)() as session:
            session.add_all([
                BotUser(id=6, telegram_id=106, referral_code="shop6", role="reseller"),
                BotUser(id=11, telegram_id=111, referral_code="c11", reseller_id=5),
                BotUser(id=12, telegram_id=112, referral_code="c12", reseller_id=6),
            ])
            await session.flush()
            session.add_all([
                UserService(id=41, bot_user_id=11, pg_user_id=41, pg_username="mine41", shop_id=5),
                UserService(id=42, bot_user_id=12, pg_user_id=42, pg_username="theirs42", shop_id=6),
            ])
            await session.flush()
            session.add_all([
                ServiceCancellation(service_id=41, user_id=11, reseller_id=5, reason="کند است", pg_user_id=41,
                                    connection_read_at=now, last_online_at=now - timedelta(days=4),
                                    sub_client="<i>Streisand</i>", used_bytes=GB, data_limit_bytes=4 * GB, prior_refunds=1),
                ServiceCancellation(service_id=42, user_id=12, reseller_id=6, reason="دیگری", pg_user_id=42,
                                    connection_read_at=now, sub_client="OtherShopClient", prior_refunds=0),
            ])
            await session.commit()

    async def test_shop_sees_its_requests_connection_escaped_and_not_another_shops(self) -> None:
        cookie = f"session={self.signer.dumps(SHOP_SESSION)}; csrf=token"
        response = await self.client.get("/finance?tab=cancellations", headers={"cookie": cookie})
        self.assertEqual(response.status_code, 200)
        body = response.text
        for expected in ("آخرین اتصال", "۴ روز پیش", "&lt;i&gt;Streisand&lt;/i&gt;", "(۲۵٪)", "<dt>لغو قبلی</dt><dd>۱ بار"):
            self.assertIn(expected, body)
        self.assertNotIn("<i>Streisand</i>", body)
        self.assertNotIn("OtherShopClient", body)
        self.assertNotIn("theirs42", body)


class SnapshotMigrationTests(unittest.TestCase):
    COLUMNS = {"connection_read_at", "last_online_at", "sub_updated_at", "sub_client", "used_bytes",
               "data_limit_bytes", "prior_refunds"}

    def test_upgrade_twice_and_downgrade_keep_existing_requests(self) -> None:
        path = ROOT / "alembic/versions/0154_cancellation_connection.py"
        spec = importlib.util.spec_from_file_location("cancellation_connection_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE service_cancellations (id INTEGER PRIMARY KEY, reason TEXT)"))
            conn.execute(text("INSERT INTO service_cancellations VALUES (1, 'old')"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                columns = {c["name"] for c in sa.inspect(conn).get_columns("service_cancellations")}
                self.assertTrue(self.COLUMNS <= columns)
                self.assertIsNone(conn.execute(text("SELECT prior_refunds FROM service_cancellations")).scalar())
                migration.downgrade()
                migration.downgrade()
                columns = {c["name"] for c in sa.inspect(conn).get_columns("service_cancellations")}
                self.assertFalse(self.COLUMNS & columns)
                self.assertEqual(conn.execute(text("SELECT reason FROM service_cancellations")).scalar(), "old")
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
