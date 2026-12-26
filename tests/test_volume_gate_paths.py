"""Every staff and automatic action that gives a customer volume is held against the shop's own limit."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy import select, update

from app.db.models import BotUser, PgBulkJob, PgBulkStep, ResellerProfile, ServiceEmergency, UserService, VolumeHold
from app.services import pg_bulk_runner as runner
from app.services.billing import GB
from app.services.bot_user_admin import admin_set_service_quota
from app.services.pasarguard import PasarGuardError
from app.services.payg_gate import reset_with_charge, switch_user_on
from app.services.pg_bulk_jobs import KIND_VOLUME, LISTING
from app.services.pg_bulk_volume import room_warning
from app.services.provision_gate import ProvisionError, hold_user_change
from app.services.service_emergency import STATUS_APPLIED, STATUS_PENDING, EmergencyError, approve_emergency
from app.services.table_bulk_ext import bulk_pg_user_action
from app.services.volume_allocation import committed_bytes, release_volume_hold
from app.services.volume_count import count_shop
from tests.fake_family_panel import FakeFamilyPanel
from tests.postgres_support import PostgresTestCase
from tests.representative_family import Member, add_member

OWNER = {
    "role": "admin", "id": 1, "username": "root", "org_principal_id": 1, "org_depth": 0, "org_parent_id": None,
    "org_status": "active", "web_owner": True, "pg_is_owner": True,
    "pg_user_actions": {"update": True, "reset_usage": True},
}
REP_USER, SUB_USER, OTHER_USER = 1, 2, 3
NOW = 1_000_000


class GatePathCase(PostgresTestCase):
    """A representative (20 GB of its own), its sub-representative (20 GB) and another shop (100 GB).

    Each has one customer that used 8 of its 10 GB.
    """

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel = FakeFamilyPanel()
        for target in ("pasarguard.get_pg", "service_emergency.get_pg", "bot_user_admin.get_pg"):
            self._patch(f"app.services.{target}", return_value=self.panel)
        for target in ("pasarguard.get_pg_for_reseller", "service_emergency.get_pg_for_reseller"):
            self._patch(f"app.services.{target}", AsyncMock(return_value=self.panel))
        self._patch("app.services.volume_count.RECOUNT_GAP", timedelta(0))
        async with self.Session() as session:
            self.rep = await add_member(session, "rep", gb=40, can_create_children=True)
            self.sub = await add_member(session, "sub", gb=20, parent_id=self.rep.principal_id)
            self.other = await add_member(session, "other", gb=100)
            session.add(BotUser(id=9000, telegram_id=9000, referral_code="c9000"))
            await session.flush()
            for user_id, member in ((REP_USER, self.rep), (SUB_USER, self.sub), (OTHER_USER, self.other)):
                self.panel.add(member.pg_username, gb=100 if member is self.other else 20)
                self.panel.add_customer(member.pg_username, user_id, gb=10)
                self.panel.use(user_id, 8)
                session.add(UserService(
                    id=user_id, bot_user_id=9000, pg_user_id=user_id, pg_username=f"u{user_id}", shop_id=member.shop_id,
                    quota_data_limit_bytes=10 * GB, quota_status="active",
                ))
            await session.commit()

    def _patch(self, target: str, *args: object, **kwargs: object) -> None:
        patcher = patch(target, *args, **kwargs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fill(self, member: Member, *, free_gb: int) -> None:
        """Leave ``free_gb`` of the shop's 20: its customer used 8 and has 2 left."""
        self.panel.add_customer(member.pg_username, 100 + member.shop_id, gb=10 - free_gb)

    async def committed(self, member: Member) -> int:
        async with self.Session() as session:
            return (await committed_bytes(session, member.shop_id) or 0) // GB

    async def holds(self) -> list[tuple[int, int, bool]]:
        async with self.Session() as session:
            rows = await session.scalars(select(VolumeHold).order_by(VolumeHold.id))
            return [(row.shop_id, row.bytes // GB, row.granted_at is not None) for row in rows]

    async def assert_same_after_a_count(self, member: Member, gb: int) -> None:
        self.assertEqual(await self.committed(member), gb)
        await count_shop(self.Session, member.shop_id)
        self.assertEqual(await self.committed(member), gb)


class UsageResetTests(GatePathCase):
    async def reset(self, user_id: int, staff: dict = OWNER) -> None:
        async with self.Session() as session:
            await reset_with_charge(session, staff, pg=self.panel, pg_user_id=user_id, now_ts=NOW)

    async def test_a_reset_gives_back_what_was_used_and_needs_room_for_it(self) -> None:
        for member, user_id in ((self.rep, REP_USER), (self.sub, SUB_USER)):
            with self.subTest(member.pg_username):
                self.fill(member, free_gb=7)
                with self.assertRaisesRegex(ProvisionError, "سقف حجم پر است"):
                    await self.reset(user_id)
                self.assertEqual(self.panel.customer(user_id)["used_traffic"], 8 * GB)
                self.panel.customers = [u for u in self.panel.customers if u["id"] < 100]
                await self.reset(user_id)
                self.assertEqual(self.panel.customer(user_id)["used_traffic"], 0)
                await self.assert_same_after_a_count(member, 18)

    async def test_a_full_shop_does_not_stop_another_one(self) -> None:
        self.fill(self.rep, free_gb=0)
        await self.reset(OTHER_USER)
        self.assertEqual(await self.committed(self.other), 18)
        self.assertEqual([shop for shop, *_ in await self.holds()], [self.other.shop_id])

    async def test_an_unknown_answer_keeps_the_volume_counted_and_a_refusal_frees_it(self) -> None:
        self.panel.refuse["u1"] = PasarGuardError("bad request", 422)
        with self.assertRaises(PasarGuardError):
            await self.reset(REP_USER)
        self.assertEqual(await self.holds(), [])
        del self.panel.refuse["u1"]
        self.panel.lose_answer["u1"] = httpx.ReadTimeout("no answer")
        with self.assertRaises(httpx.ReadTimeout):
            await self.reset(REP_USER)
        self.assertEqual(await self.holds(), [(self.rep.shop_id, 8, False)])

    async def test_the_bulk_action_of_the_table_is_held_too(self) -> None:
        self.fill(self.rep, free_gb=0)
        with patch("app.services.pg_quota.assert_can_mutate_owned_users", AsyncMock()):
            async with self.Session() as session:
                done, failed = await bulk_pg_user_action(session, OWNER, [REP_USER, OTHER_USER], "reset")
        self.assertEqual((done, failed), (1, 1))
        self.assertEqual(self.panel.customer(REP_USER)["used_traffic"], 8 * GB)


class SwitchOnTests(GatePathCase):
    async def switch(self, user_id: int) -> None:
        async with self.Session() as session:
            await switch_user_on(session, OWNER, pg=self.panel, pg_user_id=user_id)

    async def cancel(self, user_id: int) -> None:
        await self.panel.set_disabled_by_id(user_id, True)
        async with self.Session() as session:
            await session.execute(update(UserService).where(UserService.pg_user_id == user_id).values(is_cancelled=True))
            await session.commit()

    async def test_a_cancelled_customer_comes_back_only_into_free_room(self) -> None:
        for member, user_id in ((self.rep, REP_USER), (self.sub, SUB_USER)):
            with self.subTest(member.pg_username):
                await self.cancel(user_id)
                await count_shop(self.Session, member.shop_id)
                self.assertEqual(await self.committed(member), 8)  # Only the 2 GB left came free.
                self.panel.add_customer(member.pg_username, 100 + user_id, gb=11)
                await count_shop(self.Session, member.shop_id)
                with self.assertRaises(ProvisionError):
                    await self.switch(user_id)
                self.assertEqual(self.panel.customer(user_id)["status"], "disabled")
                self.panel.customer(100 + user_id)["data_limit"] = 10 * GB
                await self.switch(user_id)
                await self.assert_same_after_a_count(member, 20)

    async def test_a_customer_that_was_only_switched_off_is_still_counted(self) -> None:
        await self.panel.set_disabled_by_id(REP_USER, True)
        self.fill(self.rep, free_gb=0)
        await self.switch(REP_USER)
        self.assertEqual(await self.holds(), [])


class QuotaEditTests(GatePathCase):
    async def edit(self, user_id: int, gb: int) -> None:
        async with self.Session() as session:
            service = await session.get(UserService, user_id)
            await admin_set_service_quota(session, service, data_limit_bytes=gb * GB, staff=OWNER)

    async def test_only_what_the_customer_gains_is_counted(self) -> None:
        for member, user_id in ((self.rep, REP_USER), (self.sub, SUB_USER)):
            with self.subTest(member.pg_username):
                await self.edit(user_id, 15)
                await self.assert_same_after_a_count(member, 15)
                with self.assertRaisesRegex(ValueError, "سقف حجم پر است"):
                    await self.edit(user_id, 21)
                await self.edit(user_id, 5)  # Below what was used: nothing is left and nothing comes back.
                await count_shop(self.Session, member.shop_id)
                self.assertEqual(await self.committed(member), 8)


class EmergencyTests(GatePathCase):
    async def request(self, member: Member, user_id: int) -> int:
        async with self.Session() as session:
            row = ServiceEmergency(
                service_id=user_id, user_id=9000, shop_id=member.shop_id, status=STATUS_PENDING, gb=3, hours=24,
            )
            session.add(row)
            await session.commit()
            return int(row.id)

    async def approve(self, emergency_id: int, member: Member) -> ServiceEmergency:
        ui = {"service_emergency_enabled": "1", "service_emergency_plans": "all"}
        async with self.Session() as session:
            return await approve_emergency(session, emergency_id, shop_id=member.shop_id, actor="admin", ui=ui)

    async def test_without_room_the_request_waits_and_nothing_is_written(self) -> None:
        for member, user_id in ((self.rep, REP_USER), (self.sub, SUB_USER)):
            with self.subTest(member.pg_username):
                self.fill(member, free_gb=2)
                emergency_id = await self.request(member, user_id)
                with self.assertRaisesRegex(EmergencyError, "سقف حجم پر است"):
                    await self.approve(emergency_id, member)
                async with self.Session() as session:
                    self.assertEqual((await session.get(ServiceEmergency, emergency_id)).status, STATUS_PENDING)
                self.assertEqual(self.panel.customer(user_id)["data_limit"], 10 * GB)
                self.panel.customers = [u for u in self.panel.customers if u["id"] < 100]
                self.assertEqual((await self.approve(emergency_id, member)).status, STATUS_APPLIED)
                await self.assert_same_after_a_count(member, 13)

    async def test_a_retry_after_a_lost_answer_counts_the_gift_once(self) -> None:
        emergency_id = await self.request(self.rep, REP_USER)
        self.panel.lose_answer["u1"] = httpx.ReadTimeout("no answer")
        with self.assertRaises(EmergencyError):
            await self.approve(emergency_id, self.rep)
        self.assertEqual(await self.holds(), [(self.rep.shop_id, 3, False)])
        self.assertEqual((await self.approve(emergency_id, self.rep)).status, STATUS_APPLIED)
        await count_shop(self.Session, self.rep.shop_id)
        self.assertEqual(await self.committed(self.rep), 13)

    async def test_a_refused_retry_keeps_what_the_first_try_gave(self) -> None:
        change = {"shop_id": self.rep.shop_id, "new_limit": 13 * GB, "key": "gift"}
        await count_shop(self.Session, self.rep.shop_id)
        async with self.Session() as session:
            await hold_user_change(session, self.panel, REP_USER, **change)
            self.panel.customer(REP_USER)["data_limit"] = 13 * GB  # Written, but the answer was lost.
            retry = await hold_user_change(session, self.panel, REP_USER, **change)
            await release_volume_hold(session, retry)
            await session.commit()
        self.assertEqual(await self.holds(), [(self.rep.shop_id, 3, True)])
        await self.assert_same_after_a_count(self.rep, 13)

    async def test_a_full_day_frees_the_hold_of_the_waiting_request(self) -> None:
        emergency_id = await self.request(self.rep, REP_USER)
        with (
            patch("app.services.service_emergency._claim", AsyncMock(side_effect=EmergencyError("full"))),
            self.assertRaises(EmergencyError),
        ):
            await self.approve(emergency_id, self.rep)
        self.assertEqual(await self.holds(), [])


class BulkVolumeTests(GatePathCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self._patch("app.services.pg_bulk_runner.STEP_PAUSE_SECONDS", 0)
        self.job = PgBulkJob(kind=KIND_VOLUME, amount=5 * GB, status=LISTING, reason="x", total=3)
        self.panel.bulk_calls = []

        async def get_users(*, admin: str | None = None, limit: int, offset: int, **_: object) -> dict:
            rows = [dict(u) for u in self.panel.customers if admin in (None, u["admin"])]
            return {"users": rows[offset:offset + limit], "total": len(rows)}

        async def list_users_by_ids(ids: list[int]) -> dict:
            return {"users": [dict(u) for u in self.panel.customers if u["id"] in ids]}

        async def bulk_change_users(_field: str, ids: list[int], amount: int) -> dict:
            self.panel.bulk_calls.append(sorted(ids))
            if "bulk" in self.panel.refuse:
                raise self.panel.refuse["bulk"]
            for user_id in ids:
                self.panel.customer(user_id)["data_limit"] += amount
            return {}

        self.panel.get_users = get_users
        self.panel.list_users_by_ids = list_users_by_ids
        self.panel.bulk_change_users = bulk_change_users

    async def run_job(self) -> None:
        async with self.Session() as session:
            session.add(self.job)
            await session.commit()
        await runner.run_open_job(self.Session, self.panel)

    async def test_users_of_a_shop_without_room_are_left_out_and_the_rest_change(self) -> None:
        self.panel.customer(SUB_USER)["data_limit"] = 18 * GB  # 10 left: 18 of 20 committed.
        await self.run_job()
        self.assertEqual(self.panel.bulk_calls, [[REP_USER, OTHER_USER]])
        self.assertEqual(self.panel.customer(SUB_USER)["data_limit"], 18 * GB)
        await self.assert_same_after_a_count(self.rep, 15)
        await self.assert_same_after_a_count(self.sub, 18)
        await self.assert_same_after_a_count(self.other, 15)

    async def test_a_lost_answer_keeps_the_step_counted(self) -> None:
        self.panel.refuse["bulk"] = httpx.ReadTimeout("no answer")
        await self.run_job()
        self.assertEqual({granted for *_, granted in await self.holds()}, {False})
        self.assertEqual(await self.committed(self.rep), 15)

    async def test_a_refusal_frees_the_step(self) -> None:
        self.panel.refuse["bulk"] = PasarGuardError("bad request", 422)
        await self.run_job()
        self.assertEqual(await self.holds(), [])
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(PgBulkStep.state)), "pending")

    async def test_the_review_names_the_shops_without_room(self) -> None:
        self.panel.customer(SUB_USER)["data_limit"] = 18 * GB
        for member in (self.rep, self.sub, self.other):
            await count_shop(self.Session, member.shop_id)
        async with self.Session() as session:
            warning = await room_warning(session, self.panel, self.job)
            self.assertIn("sub", warning)
            self.assertNotIn("rep", warning)
            self.assertNotIn("other", warning)
            self.job.amount = -GB
            self.assertEqual(await room_warning(session, self.panel, self.job), "")


class SaleRenewalRefundTests(GatePathCase):
    async def test_a_nearly_empty_customer_needs_room_for_the_whole_new_period(self) -> None:
        from app.services.provision_gate import hold_user_change

        self.fill(self.rep, free_gb=4)
        async with self.Session() as session:
            # Usage carries on: 10 more on the limit is 10 more to use.
            with self.assertRaises(ProvisionError):
                await hold_user_change(session, self.panel, REP_USER, shop_id=self.rep.shop_id, new_limit=20 * GB, key="r")
            # A fresh period of the same size with the usage set back gives 8 more.
            with self.assertRaises(ProvisionError):
                await hold_user_change(
                    session, self.panel, REP_USER, shop_id=self.rep.shop_id, new_limit=10 * GB, resets_usage=True, key="r",
                )
            await hold_user_change(session, self.panel, REP_USER, shop_id=self.rep.shop_id, new_limit=14 * GB, key="r")
        self.assertEqual(await self.holds(), [(self.rep.shop_id, 4, False)])

    async def test_an_expired_customer_still_counts_until_it_is_deleted(self) -> None:
        self.panel.customer(REP_USER)["status"] = "expired"
        async with self.Session() as session:
            await session.execute(
                update(UserService).where(UserService.id == REP_USER)
                .values(quota_expire_at=datetime.now(timezone.utc) - timedelta(days=90))
            )
            await session.commit()
        await count_shop(self.Session, self.rep.shop_id)
        self.assertEqual(await self.committed(self.rep), 10)
        self.panel.customers = [u for u in self.panel.customers if u["id"] != REP_USER]
        await count_shop(self.Session, self.rep.shop_id)
        self.assertEqual(await self.committed(self.rep), 8)
        async with self.Session() as session:
            profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == self.rep.shop_id))
            self.assertEqual(profile.committed_volume_bytes, 8 * GB)
