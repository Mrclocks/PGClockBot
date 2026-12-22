"""«عملیات گروهی»: only the PasarGuard owner reaches it, and only what was reviewed is started."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from unittest import IsolatedAsyncioTestCase

from sqlalchemy import select, update

from app.db.models import PgBulkJob, ShopStaffAction
from app.services.pasarguard import PasarGuardClient
from tests.pg_bulk_panel import GB, BulkPanel, panel_user
from tests.pg_platform_account import OWNER_ROLE, PlatformAccountCase
from tests.test_pg_role_page_access import PgRoleCase
from tests.test_update_owner_only import SHOP_SESSION

BULK = "/pg/users/bulk"
ADD_DAYS = {"what": "time", "direction": "add", "days": "5"}
LIMITED_ROLE = {"id": 9, "name": "support", "is_owner": False, "permissions": {
    "users": {"read": {"scope": 2}, "update": {"scope": 2}}, "groups": {"read": True, "update": True},
    "admins": {"read": True, "update": True}}}


class BulkPageCase(PlatformAccountCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.use_account(OWNER_ROLE)

    def use_account(self, role: dict[str, Any]) -> None:
        panel = BulkPanel([panel_user(1), panel_user(2, status="expired"), panel_user(3, admin={"username": "ali"})], role)
        self.use_platform_account(panel, {"id": 1, "username": "root", "role": role})

    async def jobs(self) -> list[Any]:
        async with self.engine.connect() as conn:
            return list((await conn.execute(select(PgBulkJob.__table__).order_by(PgBulkJob.id))).all())


class BulkPageTests(BulkPageCase):
    async def test_review_counts_the_users_and_start_needs_a_reason(self) -> None:
        self.assertNotIn("err", await self.post(BULK, {**ADD_DAYS, "admin": "root"}))
        draft = (await self.jobs())[0]
        self.assertEqual((draft.status, draft.kind, draft.amount, draft.total), ("draft", "expire", 5 * 86_400, 2))
        self.assertIn(f'"{BULK}"', (await self.get_page("/pg/users")).text)
        self.assertIn(f"{BULK}/{draft.id}/start", (await self.get_page(BULK)).text)
        self.assertIn("err", await self.post(f"{BULK}/{draft.id}/start", {"reason": ""}))
        self.assertNotIn("err", await self.post(f"{BULK}/{draft.id}/start", {"reason": "server outage"}))
        self.assertIn("err", await self.post(f"{BULK}/{draft.id}/start", {"reason": "server outage"}))
        job = (await self.jobs())[0]
        self.assertEqual((job.status, job.reason), ("listing", "server outage"))
        self.assertEqual(self.panel.writes, [], "the page itself changes no user")
        async with self.engine.connect() as conn:
            logged = (await conn.execute(select(ShopStaffAction.action, ShopStaffAction.amount))).all()
        self.assertEqual([tuple(row) for row in logged], [("pg_users_bulk_change", 2)])

    async def test_values_outside_the_choices_are_refused(self) -> None:
        bad = [
            {"what": "time", "direction": "add", "days": value} for value in ("", "0", "-3", "1.5", "nan", "inf", "99999")
        ] + [
            {"what": "volume", "direction": "remove", "gigabytes": value} for value in ("", "0", "-1", "nan", "1e9")
        ] + [
            {"what": "groups", "direction": "add"}, {"what": "groups", "direction": "add", "change_groups": "77"},
            {**ADD_DAYS, "admin": "ghost"}, {**ADD_DAYS, "group": "77"}, {**ADD_DAYS, "status": "x"},
            {"what": "x", "direction": "add"}, {**ADD_DAYS, "direction": "x"}, {**ADD_DAYS, "status": "limited"},
        ]
        for form in bad:
            with self.subTest(form=form):
                self.assertIn("err", await self.post(BULK, form))
        self.assertEqual(await self.jobs(), [])

    async def test_an_old_review_and_a_second_job_are_not_started(self) -> None:
        await self.post(BULK, ADD_DAYS)
        async with self.engine.begin() as conn:
            await conn.execute(update(PgBulkJob).values(created_at=datetime.now(timezone.utc) - timedelta(hours=2)))
        old = (await self.jobs())[0].id
        self.assertIn("err", await self.post(f"{BULK}/{old}/start", {"reason": "server outage"}))
        await self.post(BULK, {"what": "volume", "direction": "remove", "gigabytes": "1.5"})
        job = (await self.jobs())[-1]
        self.assertEqual(job.amount, -int(1.5 * GB))
        await self.post(f"{BULK}/{job.id}/start", {"reason": "server outage"})
        self.assertIn("err", await self.post(BULK, ADD_DAYS))

    async def test_a_running_job_shows_progress_and_can_be_stopped(self) -> None:
        self.assertEqual((await self.get_page(f"{BULK}/status")).json(), {"open": False})
        await self.post(BULK, {"what": "groups", "direction": "add", "change_groups": "2"})
        job_id = (await self.jobs())[0].id
        await self.post(f"{BULK}/{job_id}/start", {"reason": "new location"})
        status = (await self.get_page(f"{BULK}/status")).json()
        self.assertEqual((status["open"], status["percent"], status["total"]), (True, 0, 3))
        page = (await self.get_page(BULK)).text
        self.assertIn("&lt;b&gt;دو", page)
        self.assertNotIn("<b>دو", page)
        self.assertIn("ok", await self.post(f"{BULK}/{job_id}/stop", {}))
        self.assertIn("err", await self.post(f"{BULK}/{job_id}/stop", {}))
        self.assertEqual((await self.jobs())[0].status, "stopped")

    async def test_a_draft_is_discarded_but_a_started_job_is_not(self) -> None:
        await self.post(BULK, ADD_DAYS)
        await self.post(f"{BULK}/{(await self.jobs())[0].id}/discard", {})
        self.assertEqual(await self.jobs(), [])
        await self.post(BULK, ADD_DAYS)
        job_id = (await self.jobs())[0].id
        await self.post(f"{BULK}/{job_id}/start", {"reason": "server outage"})
        await self.post(f"{BULK}/{job_id}/discard", {})
        self.assertEqual(len(await self.jobs()), 1)

    async def test_an_owner_role_taken_away_meanwhile_starts_nothing(self) -> None:
        await self.post(BULK, ADD_DAYS)
        self.panel.role = LIMITED_ROLE
        job_id = (await self.jobs())[0].id
        self.assertIn("err", await self.post(f"{BULK}/{job_id}/start", {"reason": "server outage"}))
        self.assertIn("err", await self.post(BULK, ADD_DAYS))
        self.assertEqual([job.status for job in await self.jobs()], ["draft"])


class BulkAccessTests(BulkPageCase):
    async def refused_everywhere(self) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(PgBulkJob.__table__.insert().values(id=70, kind="expire", amount=5, status="draft", total=1))
        for path, data in ((BULK, ADD_DAYS), (f"{BULK}/70/start", {"reason": "server outage"}), (f"{BULK}/70/discard", {}),
                           (f"{BULK}/70/stop", {})):
            await self.post(path, data)
        self.assertEqual([(job.id, job.status) for job in await self.jobs()], [(70, "draft")])

    async def test_a_platform_account_that_is_not_the_panel_owner_has_no_bulk_changes(self) -> None:
        self.use_account(LIMITED_ROLE)
        self.assertNotIn(f'"{BULK}"', (await self.get_page("/pg/users")).text)
        self.assertEqual((await self.get_page(BULK)).status_code, 303)
        await self.refused_everywhere()

    async def test_a_shop_has_no_bulk_changes(self) -> None:
        headers = self.headers(SHOP_SESSION)
        self.assertEqual((await self.client.get(BULK, headers=headers)).status_code, 303)
        for path in (BULK, f"{BULK}/70/start"):
            await self.client.post(path, headers=headers, data={"csrf_token": "token", **ADD_DAYS, "reason": "abcd"})
        self.assertEqual(await self.jobs(), [])


class BulkRoleTests(PgRoleCase):
    async def test_a_shop_admin_with_full_user_rights_has_no_bulk_changes(self) -> None:
        self.use_role({"users": {"read": True, "update": True}, "groups": {"read": True, "update": True}})
        self.assertNotIn(f'"{BULK}"', (await self.get("/pg/users")).text)
        self.assertEqual((await self.get(BULK)).status_code, 303)


class BulkClientTests(IsolatedAsyncioTestCase):
    async def test_a_change_without_users_is_never_sent(self) -> None:
        client = PasarGuardClient.__new__(PasarGuardClient)
        with self.assertRaises(ValueError):
            await client.bulk_change_users("expire", [], 5)
        with self.assertRaises(ValueError):
            await client.bulk_change_groups([], [1], add=True)
