"""A smaller package chosen for the next period: when it starts, what it may cost, and who may choose it."""

from __future__ import annotations

import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import sqlalchemy as sa
from fastapi import FastAPI
from sqlalchemy import select, text

from app.api.miniapp_reseller import register_miniapp_reseller
from app.db.models import BotUser, PackageChange, PgAdminSubscription, ResellerPlan, ResellerProfile, WalletTransaction
from app.services.billing import GB
from app.services.miniapp_shop import MiniScope
from app.services.package_change_report import package_change_report
from app.services.package_changes import CANCELLED, DONE, FAILED, SCHEDULE_GONE, SCHEDULED, WAY_NEXT_PERIOD
from app.services.package_schedule import (
    NOT_POSSIBLE,
    PRICE_CHANGED,
    apply_due_changes,
    cancel_scheduled,
    schedule_package,
)
from app.services.pasarguard import PasarGuardError
from app.services.pg_admin_subscription import PRICE_ABOVE_AGREED, RENEW_REFUSED, get_subscription
from app.services.plans_catalog import PlanDeleteBlocked, delete_reseller_plan
from app.services.representative_shares import Share
from app.services.reseller_package import STALE_PAGE, package_overview
from app.services.subscription_notices import NEXT_PACKAGE_OFF, notify_subscription_ending
from tests.postgres_support import scoped_sync_engine
from tests.test_package_fit import BIG, CURRENT, SMALL
from tests.test_package_upgrade import UpgradeCase

ROOT = Path(__file__).resolve().parents[1]


class ScheduleCase(UpgradeCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        notice = patch("app.services.subscription_notices.notify_shop", AsyncMock())
        self.notice = notice.start()
        self.addCleanup(notice.stop)
        await self.set_share(10, 5)

    async def choose(self, plan_id: int = SMALL, *, generation: int = 0, agreed: int = 100) -> int:
        async with self.Session() as session:
            change = await schedule_package(
                session, profile=await session.get(ResellerProfile, self.parent.profile_id), plan_id=plan_id,
                generation=generation, agreed_amount=agreed,
            )
            return int(change.id)

    async def change(self, change_id: int) -> PackageChange:
        async with self.Session() as session:
            return await session.get(PackageChange, change_id)

    async def edit(self, model, key: int, **values) -> None:
        async with self.Session() as session:
            row = await session.get(model, key)
            for name, value in values.items():
                setattr(row, name, value)
            await session.commit()

    async def end_period(self, *, ago: timedelta = timedelta(minutes=2)) -> None:
        async with self.Session() as session:
            (await get_subscription(session, "rep")).expires_at = datetime.now(timezone.utc) - ago
            await session.commit()

    async def tick(self, *, later: timedelta = timedelta()) -> dict[str, int]:
        async with self.Session() as session:
            return await apply_due_changes(session, datetime.now(timezone.utc) + later)

    async def payments(self) -> list[int]:
        async with self.Session() as session:
            return list(await session.scalars(select(WalletTransaction.amount).order_by(WalletTransaction.id)))


class ChoiceTests(ScheduleCase):
    async def test_choosing_changes_and_charges_nothing(self) -> None:
        change = await self.change(await self.choose())
        self.assertEqual((change.status, change.way, change.amount, change.direction), (SCHEDULED, WAY_NEXT_PERIOD, 100, "downgrade"))
        await self.untouched()
        self.assertEqual(await self.tick(), {"started": 0, "waiting": 0})
        await self.untouched()

    async def test_a_second_choice_replaces_the_first(self) -> None:
        first, second = await self.choose(), await self.choose()
        self.assertEqual(((await self.change(first)).status, (await self.change(second)).status), (CANCELLED, SCHEDULED))

    async def test_a_larger_an_unknown_and_the_same_package_are_refused(self) -> None:
        for plan_id in (BIG, CURRENT, 999):
            with self.subTest(plan_id=plan_id), self.assertRaisesRegex(ValueError, NOT_POSSIBLE[:20]):
                await self.choose(plan_id, agreed=9999)

    async def test_a_package_with_other_rights_is_refused(self) -> None:
        await self.edit(ResellerPlan, SMALL, web_permissions="users,payments,settings")
        with self.assertRaisesRegex(ValueError, NOT_POSSIBLE[:20]):
            await self.choose()

    async def test_an_old_page_and_a_raised_price_are_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, STALE_PAGE[:20]):
            await self.choose(generation=4)
        with self.assertRaisesRegex(ValueError, PRICE_CHANGED[:20]):
            await self.choose(agreed=99)

    async def test_an_ended_period_is_renewed_not_scheduled(self) -> None:
        await self.end_period()
        with self.assertRaisesRegex(ValueError, NOT_POSSIBLE[:20]):
            await self.choose()

    async def test_what_the_family_holds_must_fit_but_not_what_was_used(self) -> None:
        self.panel.admins["rep"]["used_traffic"] = 150 * GB
        async with self.Session() as session:
            overview = await package_overview(session, await session.get(ResellerProfile, self.parent.profile_id))
        small = next(one for one in overview.choices if one.plan.id == SMALL)
        self.assertEqual((small.may_wait, small.blocked is None), (True, False))
        await self.choose()
        await self.set_share(20, 45)
        self.panel.admins["rep"]["total_users"] = 30
        with self.assertRaisesRegex(ValueError, "۷۵ کاربر"):
            await self.choose()

    async def test_a_sub_representative_and_another_shop_choose_nothing(self) -> None:
        mine = await self.choose()
        async with self.Session() as session:
            child = await session.get(ResellerProfile, self.child.profile_id)
            with self.assertRaises(ValueError):
                await schedule_package(session, profile=child, plan_id=SMALL, generation=0, agreed_amount=100)
            await session.rollback()
            child = await session.get(ResellerProfile, self.child.profile_id)
            with self.assertRaisesRegex(ValueError, SCHEDULE_GONE[:20]):
                await cancel_scheduled(session, profile=child, change_id=mine)
        self.assertEqual((await self.change(mine)).status, SCHEDULED)

    async def test_a_cancelled_choice_never_starts(self) -> None:
        change_id = await self.choose()
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, self.parent.profile_id)
            await cancel_scheduled(session, profile=profile, change_id=change_id)
            with self.assertRaisesRegex(ValueError, SCHEDULE_GONE[:20]):
                await cancel_scheduled(session, profile=profile, change_id=change_id)
        await self.end_period()
        self.assertEqual(await self.tick(), {"started": 0, "waiting": 0})
        self.assertEqual(await self.wallet(), 1000)


class StartTests(ScheduleCase):
    async def test_the_new_period_starts_once_at_the_end(self) -> None:
        change_id = await self.choose()
        await self.end_period()
        self.assertEqual(await self.tick(), {"started": 1, "waiting": 0})
        self.assertEqual(await self.tick(later=timedelta(hours=3)), {"started": 0, "waiting": 0})
        sub, change = await self.sub(), await self.change(change_id)
        self.assertEqual((await self.wallet(), await self.total("rep"), await self.plan_of_shop()), (900, Share(100, 50), SMALL))
        self.assertGreater(sub.expires_at, datetime.now(timezone.utc) + timedelta(days=29))
        self.assertEqual((change.status, change.amount, change.error), (DONE, 100, None))
        self.assertEqual(self.notice.await_count, 1)
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(sa.func.count(PackageChange.id))), 1)

    async def test_an_empty_wallet_waits_is_told_once_and_starts_after_a_charge(self) -> None:
        change_id = await self.choose()
        await self.edit(BotUser, self.parent.shop_id, wallet_balance=99)
        await self.end_period()
        self.assertEqual(await self.tick(), {"started": 0, "waiting": 1})
        self.assertEqual(await self.tick(), {"started": 0, "waiting": 0}, "not again within the hour")
        self.assertEqual(await self.tick(later=timedelta(hours=1, minutes=1)), {"started": 0, "waiting": 0})
        self.assertEqual((self.notice.await_count, await self.wallet(), await self.total("rep")), (1, 99, Share(200, 100)))
        await self.edit(BotUser, self.parent.shop_id, wallet_balance=100)
        self.assertEqual((await self.tick(later=timedelta(hours=3)))["started"], 1)
        self.assertEqual((await self.wallet(), (await self.change(change_id)).status), (0, DONE))

    async def test_it_gives_up_after_a_day(self) -> None:
        change_id = await self.choose()
        await self.edit(BotUser, self.parent.shop_id, wallet_balance=0)
        await self.end_period(ago=timedelta(hours=25))
        await self.tick()
        self.assertEqual((await self.change(change_id)).status, FAILED)
        await self.edit(BotUser, self.parent.shop_id, wallet_balance=1000)
        await self.tick(later=timedelta(hours=2))
        self.assertEqual(await self.wallet(), 1000)

    async def test_a_price_raised_since_is_never_charged(self) -> None:
        change_id = await self.choose()
        await self.edit(ResellerPlan, SMALL, price=101)
        await self.end_period()
        await self.tick()
        self.assertEqual((await self.wallet(), (await self.change(change_id)).error), (1000, PRICE_ABOVE_AGREED))

    async def test_extras_bought_since_are_paid_at_the_agreed_prices(self) -> None:
        await self.edit(ResellerPlan, SMALL, renew_pricing_mode="from_capacity", extra_gb_price=3, keep_extra_gb_on_renew=True)
        await self.choose()
        async with self.Session() as session:
            (await get_subscription(session, "rep")).extra_gb_purchased = 10
            await session.commit()
        await self.end_period()
        self.assertEqual((await self.tick())["started"], 1)
        self.assertEqual((await self.wallet(), (await self.total("rep")).gb), (870, 110))

    async def test_a_family_that_outgrew_the_package_does_not_start_it(self) -> None:
        change_id = await self.choose()
        self.panel.admins["rep"]["total_users"] = 60
        await self.end_period()
        await self.tick()
        self.assertIn("کاربر", (await self.change(change_id)).error or "")
        self.assertEqual(await self.wallet(), 1000)

    async def test_a_refusal_of_the_panel_returns_the_money_and_keeps_the_choice(self) -> None:
        change_id = await self.choose()
        await self.end_period()
        with patch.object(self.panel, "modify_admin", AsyncMock(side_effect=PasarGuardError("no", status_code=400))):
            self.assertEqual(await self.tick(), {"started": 0, "waiting": 1})
        change = await self.change(change_id)
        self.assertEqual((change.status, change.error, await self.wallet()), (SCHEDULED, RENEW_REFUSED, 1000))
        self.assertEqual((await self.plan_of_shop(), await self.total("rep")), (CURRENT, Share(200, 100)))
        self.assertEqual((await self.tick(later=timedelta(hours=2)))["started"], 1)
        self.assertEqual(await self.wallet(), 900)

    async def test_a_choice_of_a_period_the_subscription_left_is_dropped(self) -> None:
        change_id = await self.choose()
        async with self.Session() as session:
            sub = await get_subscription(session, "rep")
            sub.last_renewed_at = datetime.now(timezone.utc)
            await session.commit()
        await self.end_period()
        await self.tick()
        self.assertEqual(((await self.change(change_id)).status, await self.wallet()), (CANCELLED, 1000))

    async def test_a_revoked_representative_is_neither_charged_nor_listed(self) -> None:
        await self.choose()
        async with self.Session() as session:
            self.assertEqual(len((await package_change_report(session, "day")).waiting), 1)
            (await get_subscription(session, "rep")).access_status = "revoked"
            await session.commit()
            self.assertEqual((await package_change_report(session, "day")).waiting, [])
        await self.end_period()
        self.assertEqual((await self.tick())["started"], 0)
        self.assertEqual((await self.wallet(), await self.plan_of_shop()), (1000, CURRENT))

    async def test_one_bad_row_does_not_stop_the_batch(self) -> None:
        await self.choose()
        await self.end_period()
        with patch("app.services.package_schedule._apply_one", AsyncMock(side_effect=RuntimeError("boom"))):
            self.assertEqual(await self.tick(), {"started": 0, "waiting": 0})
        self.assertEqual((await self.tick())["started"], 1)


class RecordTests(ScheduleCase):
    async def rows(self) -> list[tuple]:
        async with self.Session() as session:
            return [
                (row.way, row.direction, row.status, row.amount, row.from_name, row.to_name)
                for row in await session.scalars(select(PackageChange).order_by(PackageChange.id))
            ]

    async def test_every_paid_change_is_recorded_and_closes_the_waiting_choice(self) -> None:
        await self.choose()
        await self.upgrade()
        self.assertEqual(await self.rows(), [
            ("next_period", "downgrade", CANCELLED, 100, "p1", "p2"), ("difference", "upgrade", DONE, 300, "p1", "p3"),
        ])

    async def test_a_renewal_of_the_same_package_closes_the_choice_and_is_no_change(self) -> None:
        await self.choose()
        await self.move(CURRENT)
        self.assertEqual([row[2] for row in await self.rows()], [CANCELLED])

    async def test_a_refused_change_leaves_no_record_and_the_choice_waits_again(self) -> None:
        await self.choose()
        with patch.object(self.panel, "modify_admin", AsyncMock(side_effect=PasarGuardError("no", status_code=400))):
            for attempt in (self.upgrade(), self.move(SMALL)):
                with self.assertRaises(ValueError):
                    await attempt
                self.assertEqual([row[2] for row in await self.rows()], [SCHEDULED])


class NoticeTests(ScheduleCase):
    async def test_the_warning_says_what_starts_and_what_the_wallet_lacks(self) -> None:
        await self.choose()
        await self.edit(BotUser, self.parent.shop_id, wallet_balance=40)
        with patch("app.services.subscription_notices.notify_shop_owner", AsyncMock()):
            async with self.Session() as session:
                await notify_subscription_ending(session, await session.scalar(
                    select(PgAdminSubscription).where(PgAdminSubscription.pg_username == "rep")
                ))
        note = self.notice.await_args_list[0].args[2].notes[0]
        self.assertIn("p۲", note)
        self.assertIn("۶۰", note)


    async def test_the_warning_does_not_promise_a_package_that_is_off(self) -> None:
        await self.choose()
        await self.edit(ResellerPlan, SMALL, is_active=False)
        with patch("app.services.subscription_notices.notify_shop_owner", AsyncMock()):
            async with self.Session() as session:
                await notify_subscription_ending(session, await get_subscription(session, "rep"))
        self.assertEqual(self.notice.await_args_list[0].args[2].notes, [NEXT_PACKAGE_OFF.format(name="p2")])


    async def test_a_package_name_is_text_in_the_warning(self) -> None:
        await self.edit(ResellerPlan, SMALL, name="<b>A&B's")
        await self.choose()
        for is_active in (True, False):
            await self.edit(ResellerPlan, SMALL, is_active=is_active)
            self.notice.reset_mock()
            with patch("app.services.subscription_notices.notify_shop_owner", AsyncMock()):
                async with self.Session() as session:
                    await notify_subscription_ending(session, await get_subscription(session, "rep"))
            with self.subTest(is_active=is_active):
                self.assertIn("«&lt;b&gt;A&amp;B's»", self.notice.await_args_list[0].args[2].notes[0])


class DeletedPackageTests(ScheduleCase):
    async def delete(self) -> None:
        async with self.Session() as session:
            await delete_reseller_plan(session, await session.get(ResellerPlan, SMALL))
            await session.commit()

    async def test_a_package_somebody_waits_for_is_not_deleted(self) -> None:
        change_id = await self.choose()
        with self.assertRaisesRegex(PlanDeleteBlocked, "دورهٔ بعد"):
            await self.delete()
        async with self.Session() as session:
            await cancel_scheduled(
                session, profile=await session.get(ResellerProfile, self.parent.profile_id), change_id=change_id
            )
        await self.delete()
        self.assertIsNone((await self.change(change_id)).to_plan_id)

    async def test_the_choice_of_a_revoked_representative_does_not_hold_it(self) -> None:
        change_id = await self.choose()
        async with self.Session() as session:
            (await get_subscription(session, "rep")).access_status = "revoked"
            await session.commit()
        await self.delete()
        self.assertIsNone((await self.change(change_id)).to_plan_id)


class MiniAppTests(ScheduleCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.caller = self.parent.shop_id
        app = FastAPI()

        async def db():
            async with self.Session() as session:
                yield session

        async def load_user(session, _request):
            return await session.get(BotUser, self.caller)

        register_miniapp_reseller(app, get_db=db)
        for mock in (
            patch("app.api.miniapp_reseller.load_mini_user", load_user),
            patch("app.api.miniapp_reseller.mini_scope", lambda _request: MiniScope()),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def post(self, path: str, **body: object) -> int:
        return (await self.client.post(f"/api/mini/reseller/next{path}", json={"generation": 0, **body})).status_code

    async def waiting(self) -> dict | None:
        return (await self.client.get("/api/mini/reseller/subscription")).json()["waiting"]

    async def test_the_choice_is_made_shown_and_taken_back_without_paying(self) -> None:
        self.assertEqual(await self.post("", plan_id=SMALL, amount=100), 200)
        waiting = await self.waiting()
        self.assertEqual((waiting["name"], waiting["amount"]), ("p2", 100))
        self.assertEqual(await self.post("/cancel", change_id=waiting["id"]), 200)
        self.assertEqual(await self.post("/cancel", change_id=waiting["id"]), 400)
        self.assertIsNone(await self.waiting())
        self.assertEqual(await self.wallet(), 1000)

    async def plans(self) -> dict[int, dict[str, int]]:
        data = (await self.client.get("/api/mini/reseller/subscription")).json()
        return {one["id"]: {way["way"]: way["amount"] for way in one["ways"]} for one in data["plans"]}

    async def test_the_plan_comes_first_with_every_way_to_it(self) -> None:
        self.assertEqual(await self.plans(), {
            SMALL: {"renew": 100, "next_period": 100}, BIG: {"difference": 300, "fresh": 334},
        })
        await self.choose()
        self.assertEqual((await self.plans())[SMALL], {"renew": 100}, "chosen already")

    async def test_a_smaller_plan_starts_now_once_and_only_at_the_shown_price(self) -> None:
        async def move(amount: int, **body: object) -> int:
            sent = {"plan_id": SMALL, "generation": 0, "amount": amount, **body}
            return (await self.client.post("/api/mini/reseller/move", json=sent)).status_code

        self.assertEqual([await move(99), await move(True), await move(100, shop_id=1)], [400, 422, 422])
        await self.untouched()
        self.assertEqual([await move(100), await move(100)], [200, 400])
        self.assertEqual((await self.wallet(), await self.plan_of_shop()), (900, SMALL))
        self.caller = self.child.shop_id
        self.assertIn(await move(100, generation=1), (400, 403))

    async def test_others_and_bad_input_are_refused(self) -> None:
        change_id = await self.choose()
        for body in ({"plan_id": SMALL, "amount": True}, {"plan_id": 0, "amount": 1}, {"plan_id": SMALL, "amount": 1, "shop_id": 9}):
            with self.subTest(body=body):
                self.assertEqual(await self.post("", **body), 422)
        self.assertEqual(await self.post("", plan_id=SMALL, amount=99), 400)
        self.caller = self.child.shop_id
        self.assertIn(await self.post("/cancel", change_id=change_id), (400, 403))
        self.assertIn(await self.post("", plan_id=SMALL, amount=100), (400, 403))
        self.assertEqual((await self.change(change_id)).status, SCHEDULED)


class MigrationTests(unittest.TestCase):
    def test_upgrade_runs_twice_allows_one_open_choice_and_downgrades(self) -> None:
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        spec = importlib.util.spec_from_file_location("changes", ROOT / "alembic/versions/0210_package_changes.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        row = text("INSERT INTO package_changes (subscription_id, pg_username, direction, way, status)"
                   " VALUES (1, 'rep', 'downgrade', 'next_period', :status)")
        with engine.begin() as conn:
            for table in ("reseller_plans", "pg_admin_subscriptions", "bot_users"):
                conn.execute(text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
            conn.execute(text("INSERT INTO pg_admin_subscriptions VALUES (1)"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                for status in (DONE, DONE, SCHEDULED):
                    conn.execute(row, {"status": status})
                with self.assertRaises(sa.exc.IntegrityError), conn.begin_nested():
                    conn.execute(row, {"status": SCHEDULED})
                columns = {column["name"] for column in sa.inspect(conn).get_columns("package_changes")}
                self.assertEqual(columns, set(PackageChange.__table__.columns.keys()))
                migration.downgrade()
                migration.downgrade()
            self.assertFalse(sa.inspect(conn).has_table("package_changes"))
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM pg_admin_subscriptions")), 1)


if __name__ == "__main__":
    unittest.main()
