"""A bulk change reaches every listed user exactly once, also when answers are lost, and spares held services."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.db.models import BotUser, PgBulkJob, PgBulkStep, ServiceFreeze, ServiceHold, UserService
from app.services import pg_bulk_runner as runner
from app.services.pasarguard import PasarGuardError
from app.services.pg_bulk_jobs import (
    FINISHED,
    KIND_GROUPS_ADD,
    KIND_GROUPS_REMOVE,
    KIND_TIME,
    KIND_VOLUME,
    LISTING,
    STOPPED,
    stop_job,
)
from tests.pg_bulk_panel import EXPIRES, GB, BulkPanel, panel_user
from tests.postgres_support import PostgresTestCase, add_rows, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
DAY = 86_400


class BulkRunnerTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        patcher = patch.multiple(runner, STEP_PAUSE_SECONDS=0, STEP_USERS=2, LIST_PAGE=2)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def start(self, kind: str = KIND_TIME, amount: int = DAY, **fields: Any) -> int:
        async with self.Session() as session:
            job = PgBulkJob(kind=kind, amount=amount, status=LISTING, reason="x", **fields)
            session.add(job)
            await session.commit()
            return job.id

    async def run_job(self, panel: BulkPanel) -> PgBulkJob:
        await runner.run_open_job(self.Session, panel)
        return await self.job()

    async def job(self) -> PgBulkJob:
        async with self.Session() as session:
            return await session.scalar(select(PgBulkJob).order_by(PgBulkJob.id.desc()).limit(1))

    async def let_answer_time_pass(self) -> None:
        async with self.Session() as session:
            await session.execute(update(PgBulkStep).values(sent_at=datetime.now(timezone.utc) - timedelta(minutes=5)))
            await session.commit()

    def counts(self, job: PgBulkJob) -> tuple[int, int, int]:
        return job.changed, job.skipped, job.uncertain

    async def test_time_reaches_every_page_of_users_and_spares_unlimited_ones(self) -> None:
        panel = BulkPanel([panel_user(i) for i in range(1, 6)] + [panel_user(6, expire=None)])
        await self.start()
        job = await self.run_job(panel)
        self.assertEqual((job.status, self.counts(job), job.total), (FINISHED, (5, 1, 0), 6))
        self.assertEqual({u["expire"] for u in panel.users.values()}, {(EXPIRES + timedelta(days=1)).isoformat(), None})
        self.assertEqual(sorted(uid for call in panel.writes for uid in call[1]), [1, 2, 3, 4, 5])

    async def test_only_users_matching_the_saved_filters_are_changed(self) -> None:
        panel = BulkPanel([panel_user(1), panel_user(2, status="expired"), panel_user(3, admin={"username": "ali"}),
                           panel_user(4, group_ids=[2])])
        await self.start(filter_admin="root", filter_status="active", filter_group=1)
        await self.run_job(panel)
        self.assertEqual([call[1] for call in panel.writes], [(1,)])

    async def test_volume_is_not_taken_from_a_user_it_would_make_unlimited(self) -> None:
        panel = BulkPanel([panel_user(1), panel_user(2, data_limit=3 * GB), panel_user(3, data_limit=0)])
        await self.start(KIND_VOLUME, -3 * GB)
        job = await self.run_job(panel)
        self.assertEqual([panel.users[i]["data_limit"] for i in (1, 2, 3)], [7 * GB, 3 * GB, 0])
        self.assertEqual(self.counts(job), (1, 2, 0))

    async def test_groups_are_added_and_removed_only_where_needed(self) -> None:
        panel = BulkPanel([panel_user(1), panel_user(2, group_ids=[1, 2])])
        await self.start(KIND_GROUPS_ADD, 0, group_ids="2")
        self.assertEqual(self.counts(await self.run_job(panel)), (1, 1, 0))
        await self.start(KIND_GROUPS_REMOVE, 0, group_ids="1")
        self.assertEqual(self.counts(await self.run_job(panel)), (2, 0, 0))
        self.assertEqual([u["group_ids"] for u in panel.users.values()], [[2], [2]])

    async def test_a_lost_answer_that_arrived_is_not_sent_again(self) -> None:
        for kind, amount in ((KIND_TIME, DAY), (KIND_VOLUME, -6 * GB)):
            with self.subTest(kind=kind):
                panel = BulkPanel([panel_user(1), panel_user(2)])
                panel.lose_answer = "applied"
                await self.start(kind, amount)
                self.assertTrue((await self.run_job(panel)).waiting)
                await self.run_job(panel)
                self.assertEqual(len(panel.writes), 1, "too early to judge: nothing is sent")
                await self.let_answer_time_pass()
                job = await self.run_job(panel)
                self.assertEqual((job.status, self.counts(job), len(panel.writes)), (FINISHED, (2, 0, 0), 1))

    async def test_a_lost_answer_that_did_not_arrive_is_sent_again(self) -> None:
        panel = BulkPanel([panel_user(1)])
        panel.lose_answer = "dropped"
        await self.start()
        await self.run_job(panel)
        await self.let_answer_time_pass()
        job = await self.run_job(panel)
        self.assertEqual((job.status, self.counts(job), len(panel.writes)), (FINISHED, (1, 0, 0), 2))
        self.assertEqual(panel.users[1]["expire"], (EXPIRES + timedelta(days=1)).isoformat())

    async def test_a_lost_answer_that_cannot_be_judged_is_reported_not_repeated(self) -> None:
        panel = BulkPanel([panel_user(1)])
        panel.lose_answer = "dropped"
        await self.start()
        await self.run_job(panel)
        panel.users[1]["expire"] = (EXPIRES + timedelta(days=30)).isoformat()  # Renewed meanwhile.
        await self.let_answer_time_pass()
        job = await self.run_job(panel)
        self.assertEqual((job.status, self.counts(job), len(panel.writes)), (FINISHED, (0, 0, 1), 1))

    async def test_a_refusal_stops_the_job_and_an_outage_keeps_it_waiting(self) -> None:
        panel = BulkPanel([panel_user(1), panel_user(2), panel_user(3)])
        panel.read_error = PasarGuardError("down", status_code=502)
        await self.start()
        job = await self.run_job(panel)
        self.assertEqual((job.status, job.waiting, job.lease_token), (LISTING, True, None))
        panel.read_error, panel.write_error = None, PasarGuardError("secret detail", status_code=403)
        job = await self.run_job(panel)
        self.assertEqual((job.status, len(panel.writes), self.counts(job)), (STOPPED, 1, (0, 0, 0)))
        self.assertNotIn("secret", job.stop_reason)

    async def test_two_workers_never_send_the_same_users(self) -> None:
        panel = BulkPanel([panel_user(i) for i in range(1, 8)])
        await self.start()
        await asyncio.gather(*(runner.run_open_job(self.Session, panel) for _ in range(4)))
        self.assertEqual(sorted(uid for call in panel.writes for uid in call[1]), list(range(1, 8)))

    async def test_a_stopped_job_sends_nothing_more_but_settles_its_last_call(self) -> None:
        panel = BulkPanel([panel_user(1), panel_user(2), panel_user(3)])
        panel.lose_answer = "applied"
        job_id = await self.start()
        await self.run_job(panel)
        async with self.Session() as session:
            await stop_job(session, job_id)
        await self.let_answer_time_pass()
        job = await self.run_job(panel)
        self.assertEqual((job.status, self.counts(job), len(panel.writes)), (STOPPED, (2, 0, 0), 1))
        self.assertFalse(await runner.run_open_job(self.Session, panel))

    async def test_a_list_that_shrank_while_it_was_read_is_read_again(self) -> None:
        panel = BulkPanel([panel_user(i) for i in range(1, 6)])
        whole = panel.get_users

        async def shrinking(**params: Any) -> dict[str, Any]:
            answer = await whole(**params)
            panel.users.pop(1, None)
            return answer

        await self.start()
        with patch.object(panel, "get_users", shrinking):
            self.assertEqual((await self.run_job(panel)).status, LISTING)
        self.assertEqual((await self.run_job(panel)).changed, 4)

    async def test_frozen_and_held_services_keep_their_time_and_the_bot_copy_follows(self) -> None:
        now = datetime.now(timezone.utc)
        async with self.Session() as session:
            await add_rows(session, [
                BotUser(id=9, telegram_id=909, referral_code="r9"),
                *(UserService(id=i, bot_user_id=9, pg_user_id=i, pg_username=f"u{i}", notified_expire=True) for i in (1, 2, 3)),
                ServiceFreeze(service_id=1, user_id=9, remaining_seconds=5, resume_by=now, status="frozen"),
                ServiceHold(service_id=2, user_id=9, pg_user_id=2, reason="x", status="held"),
            ])
            await session.commit()
        panel = BulkPanel([panel_user(1), panel_user(2), panel_user(3)])
        await self.start()
        self.assertEqual(self.counts(await self.run_job(panel)), (1, 2, 0))
        self.assertEqual([call[1] for call in panel.writes], [(3,)])
        async with self.Session() as session:
            service = await session.get(UserService, 3)
            self.assertEqual((service.quota_expire_at, service.notified_expire), (EXPIRES + timedelta(days=1), False))
            self.assertIsNone((await session.get(UserService, 1)).quota_expire_at)

    async def test_only_one_job_is_open_at_a_time(self) -> None:
        await self.start()
        with self.assertRaises(IntegrityError):
            await self.start()


class PgBulkMigrationTests(unittest.TestCase):
    def test_upgrades_twice_and_downgrades_keeping_other_tables(self) -> None:
        path = ROOT / "alembic/versions/0183_pg_bulk_jobs.py"
        spec = importlib.util.spec_from_file_location("pg_bulk_jobs_migration", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            conn.execute(sa.text("CREATE TABLE other (id INTEGER)"))
            module.upgrade()
            module.upgrade()
            for model in (PgBulkJob, PgBulkStep):
                found = {c["name"] for c in sa.inspect(conn).get_columns(model.__tablename__)}
                self.assertEqual(found, {c.name for c in model.__table__.columns})
            conn.execute(sa.text("INSERT INTO pg_bulk_jobs (kind, status) VALUES ('expire', 'running')"))
            with self.assertRaises(IntegrityError), conn.begin_nested():
                conn.execute(sa.text("INSERT INTO pg_bulk_jobs (kind, status) VALUES ('expire', 'listing')"))
            module.downgrade()
            module.downgrade()
            self.assertEqual(sa.inspect(conn).get_table_names(), ["other"])


if __name__ == "__main__":
    unittest.main()
