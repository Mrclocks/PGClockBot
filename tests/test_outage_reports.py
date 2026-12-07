"""Outage reports: who may report, what they see, counting, alerts, resolution and shop isolation."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select, text, update

from app.db.models import BotUser, CustomerNotice, OutageIncident, OutageReport, Plan, PlanCategory, UserService
from app.services import outage_alerts, outage_reports
from app.services.outage_options import (
    NO_CATEGORY_NAME,
    NOT_A_BUYER,
    PANEL_UNAVAILABLE,
    OutageOptionsError,
    config_display_name,
    customer_outage_options,
)
from app.services.outage_reports import OutageError, ReportDraft
from app.services.outage_settings import (
    ENABLED_KEY,
    NOTIFY_REPORTERS_KEY,
    PROVINCES_KEY,
    THRESHOLD_KEY,
    WINDOW_KEY,
    OutageForm,
    OutageSettingsError,
    outage_policy,
    settings_from_form,
)
from app.services.pasarguard import PasarGuardError
from app.services.users import clear_settings_cache, set_settings_bulk
from tests.postgres_support import PostgresTestCase, add_shop_users, scoped_sync_engine

SHOP = 41
OTHER_SHOP = 42


class FakePanel:
    """Panel reads for options: users with groups, groups with inbound tags, hosts with remarks."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.user_reads: list[list[int]] = []

    async def list_users_by_ids(self, ids: list[int]) -> dict:
        if self.fail:
            raise PasarGuardError("down")
        self.user_reads.append(list(ids))
        groups = {100: [1], 101: [2], 102: [1, 2]}
        return {"users": [{"id": i, "group_ids": groups.get(i, [])} for i in ids]}

    async def get_groups(self) -> dict:
        return {"groups": [
            {"id": 1, "inbound_tags": ["de-ws"]},
            {"id": 2, "inbound_tags": ["nl-grpc"]},
            {"id": 3, "inbound_tags": ["off"], "is_disabled": True},
        ]}

    async def get_hosts(self, *, cache_max_age: float | None = None, last_good_ok: bool = False) -> list[dict]:
        return [
            {"id": 7, "remark": "🇩🇪 آلمان {USERNAME}", "inbound_tag": "de-ws"},
            {"id": 8, "remark": "🇩🇪 آلمان {USERNAME}", "inbound_tag": "de-ws"},
            {"id": 9, "remark": "🇳🇱 هلند", "inbound_tag": "nl-grpc"},
            {"id": 10, "remark": "خاموش", "inbound_tag": "de-ws", "is_disabled": True},
            {"id": 11, "remark": "دیگران", "inbound_tag": "fr"},
        ]


class SettingsFormTests(unittest.TestCase):
    def test_policy_reads_defaults_and_clamps(self) -> None:
        policy = outage_policy({WINDOW_KEY: "5", THRESHOLD_KEY: "abc"})
        self.assertFalse(policy.enabled)
        self.assertEqual(policy.window_minutes, 10)
        self.assertEqual(policy.alert_threshold, 20)
        self.assertTrue(policy.all_provinces)
        self.assertEqual(len(policy.provinces), 31)

    def test_form_needs_an_operator_and_a_province(self) -> None:
        base = {WINDOW_KEY: "60", THRESHOLD_KEY: "5", "provinces_mode": "some"}
        with self.assertRaises(OutageSettingsError):
            settings_from_form(OutageForm(base, (), ("thr",)))
        with self.assertRaises(OutageSettingsError):
            settings_from_form(OutageForm(base, ("mci",), ("nowhere",)))
        saved = settings_from_form(OutageForm({**base, ENABLED_KEY: "1"}, ("mci", "bogus"), ("thr", "esf")))
        self.assertEqual(saved[PROVINCES_KEY], "esf,thr")
        self.assertEqual(saved["outage_operators"], "mci")
        self.assertEqual(saved[ENABLED_KEY], "1")
        self.assertEqual(saved[NOTIFY_REPORTERS_KEY], "0")

    def test_form_rejects_numbers_out_of_range(self) -> None:
        for window, threshold in (("5", "1"), ("60", "-1"), ("60", "1e3"), ("99999", "1")):
            with self.assertRaises(OutageSettingsError):
                settings_from_form(OutageForm({WINDOW_KEY: window, THRESHOLD_KEY: threshold, "provinces_mode": "all"}, ("mci",), ()))

    def test_display_name_drops_panel_placeholders(self) -> None:
        self.assertEqual(config_display_name("🇩🇪 Germany {USERNAME} | {DATA_LEFT}", 3), "🇩🇪 Germany")
        self.assertEqual(config_display_name("{USERNAME}", 3), "کانفیگ 3")


class OutageCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        await self.configure(None, threshold=2)
        await self.configure(SHOP, threshold=2)
        await self.configure(OTHER_SHOP, threshold=2)

    async def configure(self, shop: int | None, *, threshold: int = 2, notify: bool = True, enabled: bool = True) -> None:
        async with self.Session() as session:
            await set_settings_bulk(session, {
                ENABLED_KEY: "1" if enabled else "0", THRESHOLD_KEY: str(threshold),
                NOTIFY_REPORTERS_KEY: "1" if notify else "0", WINDOW_KEY: "60",
            }, reseller_id=shop or 0)
        clear_settings_cache()

    async def customer(self, user_id: int, shop: int | None = None) -> int:
        async with self.Session() as session:
            session.add(BotUser(id=user_id, telegram_id=900000 + user_id, referral_code=f"c{user_id}", reseller_id=shop))
            await session.commit()
        return user_id

    async def submit(self, user_id: int, shop: int | None, hosts: dict[int, str] | None = None, **kw) -> outage_reports.SubmitResult:
        draft = ReportDraft(hosts={7: "آلمان"} if hosts is None else hosts, operators=kw.pop("operators", ("irancell",)),
                            province=kw.pop("province", "thr"), is_bulk=kw.pop("is_bulk", False))
        async with self.Session() as session:
            return await outage_reports.submit_report(session, user_id=user_id, shop_id=shop, draft=draft)

    async def incidents(self) -> list[OutageIncident]:
        async with self.Session() as session:
            return list(await session.scalars(select(OutageIncident).order_by(OutageIncident.id)))

    async def count(self, model) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(func.count()).select_from(model)))


class SubmitTests(OutageCase):
    async def test_repeated_report_in_window_is_counted_once(self) -> None:
        user = await self.customer(500, SHOP)
        first = await self.submit(user, SHOP, {7: "آلمان", 9: "هلند"}, operators=("irancell", "mci"))
        again = await self.submit(user, SHOP, {7: "آلمان"})
        self.assertEqual((first.added, first.repeated), (2, 0))
        self.assertEqual((again.added, again.repeated), (0, 1))
        self.assertEqual(await self.count(OutageReport), 4)

    async def test_concurrent_submissions_of_one_customer_store_one_report(self) -> None:
        user = await self.customer(501, SHOP)
        results = await asyncio.gather(*(self.submit(user, SHOP) for _ in range(4)))
        self.assertEqual(sum(r.added for r in results), 1)
        self.assertEqual(await self.count(OutageReport), 1)

    async def test_report_updates_shop_and_platform_incidents(self) -> None:
        await self.submit(await self.customer(502, SHOP), SHOP)
        scopes = sorted((i.reseller_id or 0, i.pg_host_id, i.status) for i in await self.incidents())
        self.assertEqual(scopes, [(0, 7, "open"), (SHOP, 7, "open")])

    async def test_platform_customer_opens_only_the_platform_incident(self) -> None:
        await self.submit(await self.customer(503), None)
        self.assertEqual([(i.reseller_id, i.pg_host_id) for i in await self.incidents()], [(None, 7)])

    async def test_choices_outside_the_shop_settings_are_refused(self) -> None:
        user = await self.customer(504, SHOP)
        for kw in ({"operators": ("nope",)}, {"province": "atlantis"}, {"operators": ()}):
            with self.assertRaises(OutageError):
                await self.submit(user, SHOP, **kw)
        with self.assertRaises(OutageError):
            await self.submit(user, SHOP, {})
        self.assertEqual(await self.count(OutageReport), 0)

    async def test_disabled_shop_refuses_reports(self) -> None:
        await self.configure(SHOP, enabled=False)
        with self.assertRaises(OutageError):
            await self.submit(await self.customer(505, SHOP), SHOP)

    async def test_quiet_incident_is_replaced_by_a_new_one(self) -> None:
        await self.submit(await self.customer(506, SHOP), SHOP)
        async with self.Session() as session:
            await session.execute(update(OutageIncident).values(last_report_at=datetime.now(timezone.utc) - timedelta(hours=3)))
            await session.execute(update(OutageReport).values(created_at=datetime.now(timezone.utc) - timedelta(hours=3)))
            await session.commit()
        await self.submit(await self.customer(507, SHOP), SHOP)
        statuses = sorted((i.reseller_id or 0, i.status) for i in await self.incidents())
        self.assertEqual(statuses, [(0, "expired"), (0, "open"), (SHOP, "expired"), (SHOP, "open")])


class AlertTests(OutageCase):
    async def test_threshold_counts_distinct_customers_and_alerts_once(self) -> None:
        user = await self.customer(510, SHOP)
        await self.submit(user, SHOP, operators=("irancell", "mci"))
        self.assertEqual({i.alert_status for i in await self.incidents()}, {"none"})
        await self.submit(await self.customer(511, SHOP), SHOP)
        self.assertEqual({i.alert_status for i in await self.incidents()}, {"pending"})
        sent: list[outage_alerts.OutageAlert] = []

        async def send(alert):
            sent.append(alert)
            return "sent"

        for _ in range(2):
            async with self.Session() as session:
                await outage_alerts.process_outage_alerts(session, send)
        self.assertEqual(sorted(a.shop_id or 0 for a in sent), [0, SHOP])
        self.assertIn("۲ مشتری", sent[0].text)
        self.assertEqual({i.alert_status for i in await self.incidents()}, {"sent"})

    async def test_platform_counts_every_shop_but_a_shop_only_its_own(self) -> None:
        await self.configure(SHOP, threshold=2)
        await self.submit(await self.customer(512, SHOP), SHOP)
        await self.submit(await self.customer(513, OTHER_SHOP), OTHER_SHOP)
        alerts = {(i.reseller_id or 0): i.alert_status for i in await self.incidents()}
        self.assertEqual(alerts, {0: "pending", SHOP: "none", OTHER_SHOP: "none"})

    async def test_zero_threshold_never_alerts(self) -> None:
        await self.configure(None, threshold=0)
        await self.configure(SHOP, threshold=0)
        for uid in (514, 515, 516):
            await self.submit(await self.customer(uid, SHOP), SHOP)
        self.assertEqual({i.alert_status for i in await self.incidents()}, {"none"})

    async def test_crash_while_sending_goes_to_review_not_resent(self) -> None:
        for uid in (517, 518):
            await self.submit(await self.customer(uid), None)
        async with self.Session() as session:
            await session.execute(update(OutageIncident).values(
                alert_status="sending", alert_attempted_at=datetime.now(timezone.utc) - timedelta(minutes=10)))
            await session.commit()

        async def send(alert):
            raise AssertionError("must not resend")

        async with self.Session() as session:
            await outage_alerts.process_outage_alerts(session, send)
        self.assertEqual({i.alert_status for i in await self.incidents()}, {"review"})

    async def test_alert_text_escapes_names(self) -> None:
        await self.submit(await self.customer(519), None, {7: "<b>x</b>"})
        incident = (await self.incidents())[0]
        async with self.Session() as session:
            stats = (await outage_reports.incident_stats_many(session, [incident.id]))[incident.id]
        text = outage_reports.incident_alert_text(incident, stats, window_minutes=60)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", text)
        self.assertIn("ایرانسل", text)
        self.assertIn("تهران", text)


class ResolveTests(OutageCase):
    async def resolve(self, incident_id: int, scope: int | None) -> outage_reports.ResolveResult:
        async with self.Session() as session:
            return await outage_reports.resolve_incident(session, incident_id, scope=scope)

    async def notices(self) -> list[CustomerNotice]:
        async with self.Session() as session:
            return list(await session.scalars(select(CustomerNotice).order_by(CustomerNotice.bot_user_id)))

    async def test_resolve_notifies_each_reporter_once(self) -> None:
        user = await self.customer(520, SHOP)
        await self.submit(user, SHOP, operators=("irancell", "mci"))
        shop_incident = next(i for i in await self.incidents() if i.reseller_id == SHOP)
        result = await self.resolve(shop_incident.id, SHOP)
        self.assertEqual(result.notified, 1)
        notices = await self.notices()
        self.assertEqual([(n.bot_user_id, n.shop_id, n.action) for n in notices], [(user, SHOP, "outage_resolved")])
        with self.assertRaises(OutageError):
            await self.resolve(shop_incident.id, SHOP)
        platform = next(i for i in await self.incidents() if i.reseller_id is None)
        self.assertEqual((await self.resolve(platform.id, None)).notified, 0)
        self.assertEqual(len(await self.notices()), 1)

    async def test_shop_cannot_resolve_another_shops_or_the_platform_incident(self) -> None:
        await self.submit(await self.customer(521, SHOP), SHOP)
        for incident in await self.incidents():
            with self.assertRaises(OutageError):
                await self.resolve(incident.id, OTHER_SHOP)
        platform = next(i for i in await self.incidents() if i.reseller_id is None)
        with self.assertRaises(OutageError):
            await self.resolve(platform.id, SHOP)
        self.assertEqual({i.status for i in await self.incidents()}, {"open"})

    async def test_platform_resolution_closes_shop_incidents_and_tells_every_shop(self) -> None:
        await self.submit(await self.customer(522, SHOP), SHOP)
        await self.submit(await self.customer(523, OTHER_SHOP), OTHER_SHOP)
        platform = next(i for i in await self.incidents() if i.reseller_id is None)
        self.assertEqual((await self.resolve(platform.id, None)).notified, 2)
        self.assertEqual({i.status for i in await self.incidents()}, {"resolved"})
        self.assertEqual(sorted(n.shop_id for n in await self.notices()), [SHOP, OTHER_SHOP])

    async def test_no_message_when_the_shop_turned_it_off(self) -> None:
        await self.configure(SHOP, notify=False)
        await self.submit(await self.customer(524, SHOP), SHOP)
        shop_incident = next(i for i in await self.incidents() if i.reseller_id == SHOP)
        self.assertEqual((await self.resolve(shop_incident.id, SHOP)).notified, 0)
        self.assertEqual(await self.notices(), [])

    async def test_platform_resolution_respects_a_shop_that_turned_messages_off(self) -> None:
        await self.configure(SHOP, notify=False)
        await self.submit(await self.customer(525, SHOP), SHOP)
        await self.submit(await self.customer(526, OTHER_SHOP), OTHER_SHOP)
        platform = next(i for i in await self.incidents() if i.reseller_id is None)
        self.assertEqual((await self.resolve(platform.id, None)).notified, 1)
        self.assertEqual([n.shop_id for n in await self.notices()], [OTHER_SHOP])

    async def test_customer_can_report_again_after_the_fix(self) -> None:
        user = await self.customer(527, SHOP)
        await self.submit(user, SHOP)
        shop_incident = next(i for i in await self.incidents() if i.reseller_id == SHOP)
        await self.resolve(shop_incident.id, SHOP)
        self.assertEqual((await self.submit(user, SHOP)).added, 1)
        self.assertIn((SHOP, "open"), [(i.reseller_id, i.status) for i in await self.incidents()])

    async def test_resolving_an_old_incident_leaves_the_newer_outage_alone(self) -> None:
        await self.submit(await self.customer(528, SHOP), SHOP)
        hours_ago = datetime.now(timezone.utc) - timedelta(hours=3)
        async with self.Session() as session:
            await session.execute(update(OutageIncident).values(opened_at=hours_ago, last_report_at=hours_ago))
            await session.execute(update(OutageReport).values(created_at=hours_ago))
            await session.commit()
        await self.submit(await self.customer(529, SHOP), SHOP)
        old_platform = next(i for i in await self.incidents() if i.reseller_id is None and i.status == "expired")
        self.assertEqual((await self.resolve(old_platform.id, None)).notified, 1)
        self.assertEqual([n.bot_user_id for n in await self.notices()], [528])
        open_now = sorted(i.reseller_id or 0 for i in await self.incidents() if i.status == "open")
        self.assertEqual(open_now, [0, SHOP])


class BoardTests(OutageCase):
    async def test_board_shows_only_the_scope_with_breakdowns(self) -> None:
        await self.submit(await self.customer(530, SHOP), SHOP, operators=("irancell", "mci"), province="esf")
        await self.submit(await self.customer(531, SHOP), SHOP, operators=("mci",), is_bulk=True)
        await self.submit(await self.customer(532, OTHER_SHOP), OTHER_SHOP, {9: "هلند"})
        async with self.Session() as session:
            board = await outage_reports.incident_board(session, SHOP)
            platform = await outage_reports.incident_board(session, None)
        self.assertEqual([row.incident.pg_host_id for row in board.active], [7])
        stats = board.active[0].stats
        self.assertEqual((stats.customers, stats.bulk_customers), (2, 1))
        self.assertEqual([(t.key, t.label, t.count) for t in stats.operators], [("mci", "همراه اول", 2), ("irancell", "ایرانسل", 1)])
        self.assertEqual(sorted((t.key, t.count) for t in stats.provinces), [("esf", 1), ("thr", 1)])
        self.assertEqual(sorted(row.incident.pg_host_id for row in platform.active), [7, 9])

    async def test_board_lists_reporters_by_name_newest_first_within_the_shop(self) -> None:
        named = await self.customer(533, SHOP)
        handle = await self.customer(534, SHOP)
        other_shop = await self.customer(535, OTHER_SHOP)
        async with self.Session() as session:
            await session.execute(update(BotUser).where(BotUser.id == named).values(full_name="  مریم  "))
            await session.execute(update(BotUser).where(BotUser.id == handle).values(username="@ali"))
            await session.commit()
        await self.submit(named, SHOP, operators=("tci", "mci"), province="esf")
        await self.submit(handle, SHOP)
        await self.submit(other_shop, OTHER_SHOP)
        async with self.Session() as session:
            shop_board = await outage_reports.incident_board(session, SHOP)
            platform = await outage_reports.incident_board(session, None)
        people = shop_board.active[0].reporters
        self.assertEqual([p.name for p in people], ["@ali", "مریم"])
        self.assertEqual([t.key for t in people[1].operators], ["mci", "tci"])
        self.assertEqual([t.label for t in people[1].provinces], ["اصفهان"])
        self.assertEqual(len(platform.active[0].reporters), 3)

    async def test_reporter_list_is_bounded(self) -> None:
        for user_id in range(540, 540 + outage_reports.REPORTERS_SHOWN + 2):
            await self.submit(await self.customer(user_id, SHOP), SHOP)
        async with self.Session() as session:
            row = (await outage_reports.incident_board(session, SHOP)).active[0]
        self.assertEqual(row.stats.customers, outage_reports.REPORTERS_SHOWN + 2)
        self.assertEqual(len(row.reporters), outage_reports.REPORTERS_SHOWN)

    async def test_expire_and_purge(self) -> None:
        await self.submit(await self.customer(533, SHOP), SHOP)
        old = datetime.now(timezone.utc) - timedelta(days=40)
        async with self.Session() as session:
            await session.execute(update(OutageIncident).values(last_report_at=old, opened_at=old))
            await session.execute(update(OutageReport).values(created_at=old))
            await session.commit()
            self.assertEqual(await outage_reports.expire_quiet_incidents(session), 2)
            self.assertEqual(await outage_reports.purge_old_reports(session), 1)
        self.assertEqual(await self.count(OutageReport), 0)
        self.assertEqual(await self.count(OutageIncident), 0)


class OptionsTests(OutageCase):
    async def seed_services(self, user_id: int, shop: int | None, *, trial: bool = False, status: str | None = None) -> None:
        async with self.Session() as session:
            cat_a = PlanCategory(name="اقتصادی", owner_reseller_id=shop)
            cat_b = PlanCategory(name="ویژه", owner_reseller_id=shop)
            session.add_all([cat_a, cat_b])
            await session.flush()
            plan_a = Plan(name="الف", price=1, category_id=cat_a.id, is_trial=trial)
            plan_b = Plan(name="ب", price=1, category_id=cat_b.id)
            session.add_all([plan_a, plan_b])
            await session.flush()
            session.add_all([
                UserService(bot_user_id=user_id, plan_id=plan_a.id, pg_user_id=100, pg_username="u100", shop_id=shop, quota_status=status),
                UserService(bot_user_id=user_id, plan_id=plan_b.id, pg_user_id=101, pg_username="u101", shop_id=shop, quota_status=status),
                UserService(bot_user_id=user_id, plan_id=None, pg_user_id=102, pg_username="u102", shop_id=shop, quota_status=status),
            ])
            await session.commit()

    async def options(self, user_id: int, shop: int | None, panel: FakePanel | None = None):
        async with self.Session() as session:
            return await customer_outage_options(session, user_id, shop, pg=panel or FakePanel())

    async def test_categories_and_configs_come_from_active_services(self) -> None:
        user = await self.customer(540, SHOP)
        await self.seed_services(user, SHOP)
        panel = FakePanel()
        options = await self.options(user, SHOP, panel)
        self.assertEqual([c.name for c in options.categories], ["اقتصادی", "ویژه", NO_CATEGORY_NAME])
        self.assertEqual([(c.name, c.host_ids) for c in options.configs], [("🇩🇪 آلمان", (7, 8)), ("🇳🇱 هلند", (9,))])
        self.assertEqual(options.configs_of([0]), [0])
        self.assertEqual(options.configs_of([1, 2]), [0, 1])
        self.assertEqual(len(panel.user_reads), 1)

    async def test_only_buyers_with_an_active_service_may_report(self) -> None:
        nobody = await self.customer(541, SHOP)
        with self.assertRaisesRegex(OutageOptionsError, NOT_A_BUYER):
            await self.options(nobody, SHOP)
        expired = await self.customer(542, SHOP)
        await self.seed_services(expired, SHOP, status="expired")
        with self.assertRaisesRegex(OutageOptionsError, NOT_A_BUYER):
            await self.options(expired, SHOP)

    async def test_services_of_another_shop_do_not_count(self) -> None:
        user = await self.customer(543, SHOP)
        await self.seed_services(user, OTHER_SHOP)
        with self.assertRaisesRegex(OutageOptionsError, NOT_A_BUYER):
            await self.options(user, SHOP)

    async def test_trial_service_is_not_a_purchase(self) -> None:
        user = await self.customer(544, SHOP)
        await self.seed_services(user, SHOP, trial=True)
        options = await self.options(user, SHOP)
        self.assertNotIn("اقتصادی", [c.name for c in options.categories])

    async def test_panel_failure_gives_a_safe_message(self) -> None:
        user = await self.customer(545, SHOP)
        await self.seed_services(user, SHOP)
        with self.assertRaisesRegex(OutageOptionsError, PANEL_UNAVAILABLE):
            await self.options(user, SHOP, FakePanel(fail=True))


class OutageMigrationTests(PostgresTestCase):
    create_tables = False

    def test_upgrade_twice_then_downgrade_keeps_existing_rows(self) -> None:
        path = Path(__file__).resolve().parents[1] / "alembic/versions/0162_outage_reports.py"
        spec = importlib.util.spec_from_file_location("outage_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE bot_users (id INTEGER PRIMARY KEY)"))
            conn.execute(text("INSERT INTO bot_users VALUES (1)"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                conn.execute(text(
                    "INSERT INTO outage_incidents (reseller_id, pg_host_id) VALUES (NULL, 7)"
                ))
                with self.assertRaises(sa.exc.IntegrityError), conn.begin_nested():
                    conn.execute(text("INSERT INTO outage_incidents (reseller_id, pg_host_id) VALUES (NULL, 7)"))
                migration.downgrade()
                self.assertNotIn("outage_reports", sa.inspect(conn).get_table_names())
                self.assertEqual(conn.execute(text("SELECT id FROM bot_users")).scalar(), 1)
                migration.upgrade()
                self.assertIn("outage_incidents", sa.inspect(conn).get_table_names())
        engine.dispose()
