"""The periods of a representative family: refills, own ends, and what moves into a first package."""

from __future__ import annotations

import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select, update

from app.db.models import AccountHold, Base, PgAdminSubscription, ResellerPlan, ResellerProfile
from app.jobs import representative_families
from app.services import representative_desk as desk
from app.services.billing import GB
from app.services.billing_mode import switch_billing_mode
from app.services.org_principals import attach_org_principal_fields, get_principal
from app.services.pasarguard import PasarGuardError
from app.services.period_refills import finish_pending_refills
from app.services.pg_admin_subscription import (
    RENEW_REFUSED,
    admin_adjust_reseller_subscription,
    get_subscription,
    renew_subscription,
    run_subscription_expiry_tick,
    start_or_refresh_subscription,
)
from app.services.principal_lifecycle import PrincipalLifecycleError
from app.services.representative_cascade import OWN_END_REASON, settle_children
from app.services.representative_child_period import DAYS_INVALID, tell_ended_children
from app.services.representative_parent_state import CHILD_ENDED, GRACE, sale_refusal
from app.services.representative_rights import attach_family_rights
from app.services.representative_shares import ShareError
from tests.postgres_support import scoped_sync_engine
from tests.representative_family import Member, add_member
from tests.test_representative_shares import FamilyCase

TIMEOUT = PasarGuardError("timeout")


class PeriodCase(FamilyCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        for target in ("app.services.representative_desk.get_pg", "app.jobs.representative_families.get_pg"):
            patcher = patch(target, return_value=self.panel)
            patcher.start()
            self.addCleanup(patcher.stop)
        for target in (
            "app.services.representative_cascade.sync_shop_bots", "app.services.representative_cascade.notify_hold",
            "app.services.pg_admin_subscription._sync_shop_bot",
        ):
            patcher = patch(target, AsyncMock())
            patcher.start()
            self.addCleanup(patcher.stop)

    async def plan(self, session, gb: int = 200, **values: object) -> ResellerPlan:
        plan = ResellerPlan(**{
            "name": f"p{gb}", "duration_days": 30, "plan_kind": "subscription", "billing_mode": "fixed", "is_active": True,
            "included_gb": gb, "included_users": 100, "price": 0, **values,
        })
        session.add(plan)
        await session.commit()
        return plan

    async def renew(self, gb: int = 200, **values: object) -> dict:
        moving = bool(values.pop("moving", False))
        async with self.Session() as session:
            plan = await self.plan(session, gb, **values)
            return await renew_subscription(
                session, sub=await get_subscription(session, "rep"), plan=plan, payer=None, charge_wallet=False, moving=moving,
            )

    async def staff(self, member: Member) -> dict:
        async with self.Session() as session:
            principal = await get_principal(session, member.principal_id)
            staff = attach_org_principal_fields({"role": "principal", "username": member.pg_username}, principal)
            return await attach_family_rights(session, staff)

    async def end(self, days: object, *, by: Member | None = None) -> datetime | None:
        staff = await self.staff(by or self.parent)
        async with self.Session() as session:
            return await desk.change_end(session, staff, self.child.principal_id, days)

    async def card(self) -> desk.ChildCard:
        staff = await self.staff(self.parent)
        async with self.Session() as session:
            return await desk.child_card(session, await desk.managed_family(session, staff, self.child.principal_id))

    async def sub(self, name: str = "sub") -> PgAdminSubscription:
        async with self.Session() as session:
            return await get_subscription(session, name)

    async def set_sub(self, name: str, **values: object) -> None:
        async with self.Session() as session:
            await session.execute(update(PgAdminSubscription).where(PgAdminSubscription.pg_username == name).values(**values))
            await session.commit()

    async def refusal(self) -> str | None:
        async with self.Session() as session:
            return await sale_refusal(session, self.child.shop_id)


class RefillTests(PeriodCase):
    def reset_fails(self, name: str, *, after: bool = False, error: Exception = TIMEOUT):
        real, calls = self.panel.reset_admin_usage, []

        async def reset(username: str) -> dict:
            calls.append(username)
            if username == name and not after:
                raise error
            answer = await real(username)
            if username == name:
                raise error
            return answer

        self.panel.reset_admin_usage = reset
        self.addCleanup(setattr, self.panel, "reset_admin_usage", real)
        return calls, lambda: setattr(self.panel, "reset_admin_usage", real)

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.set_share(50, 20)
        self.panel.admins["rep"]["used_traffic"] = 40 * GB
        self.panel.admins["sub"]["used_traffic"] = 50 * GB

    def used(self, name: str) -> int:
        return self.panel.admins[name]["used_traffic"] // GB

    async def test_a_share_the_panel_did_not_refill_is_refilled_by_the_job(self) -> None:
        _calls, works_again = self.reset_fails("sub")
        self.assertTrue((await self.renew())["warnings"])
        self.assertEqual((self.used("rep"), self.used("sub")), (0, 50))
        self.assertTrue((await self.sub()).refill_pending)
        works_again()
        with patch.object(representative_families, "SessionLocal", self.Session):
            await representative_families.run_representative_families()
        self.assertEqual(self.used("sub"), 0)
        self.assertFalse((await self.sub()).refill_pending)

    async def test_a_reset_whose_answer_was_lost_is_not_sent_again(self) -> None:
        calls, _works = self.reset_fails("sub", after=True)
        await self.renew()
        self.panel.admins["sub"]["used_traffic"] = 3 * GB  # used in the new period
        self.assertEqual(await finish_pending_refills(self.Session, self.panel), ["sub"])
        self.assertEqual((calls.count("sub"), self.used("sub")), (1, 3))

    async def test_the_own_refill_of_a_representative_is_repeated_too(self) -> None:
        _calls, works_again = self.reset_fails("rep")
        self.assertFalse((await self.renew())["usage_reset"])
        works_again()
        await finish_pending_refills(self.Session, self.panel)
        self.assertEqual(self.used("rep"), 0)

    async def test_a_refused_renewal_leaves_nothing_to_refill(self) -> None:
        self.reset_fails("rep", error=PasarGuardError("no", 422))
        with self.assertRaisesRegex(ValueError, RENEW_REFUSED[:20]):
            await self.renew()
        async with self.Session() as session:
            waiting = await session.scalar(
                select(func.count()).select_from(PgAdminSubscription).where(PgAdminSubscription.refill_pending)
            )
        self.assertEqual((waiting, self.used("sub")), (0, 50))


class OwnEndTests(PeriodCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.set_share(50, 20)
        await self.sell(self.child, 10)

    async def pass_end(self, ago: timedelta) -> None:
        await self.set_sub("sub", expires_at=datetime.now(timezone.utc) - ago, expired_at=None)

    async def holds(self) -> list[AccountHold]:
        async with self.Session() as session:
            return list(await session.scalars(select(AccountHold)))

    async def test_an_end_closes_sales_at_once_and_customers_after_the_grace(self) -> None:
        await self.pass_end(timedelta(hours=1))
        async with self.Session() as session:
            await run_subscription_expiry_tick(session)
        await settle_children(self.Session)
        self.assertEqual(await self.refusal(), CHILD_ENDED)
        self.assertEqual(self.panel.customers[0]["status"], "active")
        self.assertEqual((await self.holds(), (await self.sub()).access_status), ([], "active"))
        card = await self.card()
        self.assertEqual((card.status[1], card.refusal), ("زمان تمام شده", CHILD_ENDED))
        await self.pass_end(GRACE + timedelta(hours=1))
        self.assertEqual(await settle_children(self.Session), [self.child.shop_id])
        self.assertEqual([hold.reason for hold in await self.holds()], [OWN_END_REASON])

    async def test_more_time_from_the_parent_brings_everything_back(self) -> None:
        await self.pass_end(GRACE + timedelta(hours=1))
        await settle_children(self.Session)
        await self.end(10)
        self.assertIsNone(await self.refusal())
        self.assertEqual([hold.status for hold in await self.holds()], ["releasing"])
        self.assertEqual((await self.card()).days_left, 10)

    async def test_time_restores_one_whose_subscription_was_ended_by_an_earlier_version(self) -> None:
        await self.set_sub("sub", access_status="expired", expired_at=datetime.now(timezone.utc))
        self.panel.admins["sub"]["status"] = "disabled"
        async with self.Session() as session:
            await session.execute(
                update(ResellerProfile).where(ResellerProfile.id == self.child.profile_id).values(is_active=False)
            )
            await session.commit()
        self.assertEqual(await self.refusal(), CHILD_ENDED)
        await self.end(None)
        async with self.Session() as session:
            self.assertTrue((await session.get(ResellerProfile, self.child.profile_id)).is_active)
        self.assertEqual(self.panel.admins["sub"]["status"], "active")
        self.assertIsNone(await self.refusal())

    async def test_the_same_number_of_days_does_not_move_the_end(self) -> None:
        first = await self.end(10)
        self.assertEqual(await self.end(10), first)
        self.assertIsNone(await self.end(None))

    async def test_only_its_own_parent_may_change_the_end(self) -> None:
        async with self.Session() as session:
            other = await add_member(session, "other")
            await session.execute(update(ResellerProfile).values(can_create_children=True))
            await session.commit()
        for stranger in (other, self.child):
            with self.assertRaises(PrincipalLifecycleError):
                await self.end(10, by=stranger)
        for bad in (0, -1, True, 3651, "5"):
            with self.assertRaisesRegex(ShareError, DAYS_INVALID[:20]):
                await self.end(bad)

    async def test_its_end_is_told_once_without_an_offer_to_renew(self) -> None:
        await self.pass_end(timedelta(hours=1))
        shop, parent = AsyncMock(), AsyncMock()
        notices = "app.services.subscription_notices"
        with patch(f"{notices}.notify_shop", shop), patch(f"{notices}.notify_shop_owner", parent):
            self.assertEqual(await tell_ended_children(self.Session), 1)
            self.assertEqual(await tell_ended_children(self.Session), 0)
        self.assertEqual((shop.await_count, parent.await_count), (1, 1))
        self.assertNotIn("markup", shop.await_args.kwargs)

    async def test_days_from_the_owner_reopen_sales_too(self) -> None:
        await self.pass_end(timedelta(hours=1))
        with patch("app.services.subscription_notices.notify_subscription_ended", AsyncMock()):
            await tell_ended_children(self.Session)
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, self.child.profile_id)
            await admin_adjust_reseller_subscription(session, profile, extra_days=5)
        self.assertIsNone(await self.refusal())
        self.assertIsNone((await self.sub()).expired_at)


class PrepaidVolumeTests(PeriodCase):
    """``rep`` pays per use and has bought 50 gigabytes for ``sub``."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.set_share(50, 20)
        async with self.Session() as session:
            await session.execute(
                update(ResellerProfile).where(ResellerProfile.id == self.parent.profile_id).values(billing_mode="payg")
            )
            await session.commit()
        await self.set_sub("rep", base_gb=0, base_users=0)
        self.panel.admins["rep"].update(data_limit=None, permission_overrides=None)

    async def to_fixed(self) -> None:
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, self.parent.profile_id)
            await switch_billing_mode(session, profile, "fixed", confirmed=True)

    async def test_the_first_package_is_whole_next_to_the_prepaid_volume(self) -> None:
        await self.to_fixed()
        await self.renew(100, moving=True)
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("sub")), (100, 50))
        self.assertEqual((await self.sub("rep")).prepaid_gb, 0)

    async def test_a_package_smaller_than_the_prepaid_volume_is_not_refused(self) -> None:
        await self.to_fixed()
        await self.renew(40, moving=True)
        self.assertEqual(self.panel.gb("rep"), 40)

    async def test_the_next_period_holds_the_shares_in_the_package_itself(self) -> None:
        await self.to_fixed()
        await self.renew(100, moving=True)
        await self.renew(100)
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("sub")), (50, 50))

    async def test_a_package_granted_directly_keeps_the_prepaid_volume(self) -> None:
        await self.to_fixed()
        async with self.Session() as session:
            await start_or_refresh_subscription(session, pg_username="rep", plan=await self.plan(session, 100))
            await session.commit()
        self.assertEqual(self.panel.gb("rep"), 100)

    async def test_a_refused_package_keeps_the_prepaid_volume_for_the_next_one(self) -> None:
        await self.to_fixed()
        self.panel.refuse["rep"] = PasarGuardError("no", 422)
        with self.assertRaises(ValueError):
            await self.renew(100, moving=True)
        self.assertEqual((await self.sub("rep")).prepaid_gb, 50)


class SoldVolumeTests(PeriodCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            await session.execute(
                update(ResellerProfile).where(ResellerProfile.id == self.parent.profile_id).values(allow_volume_oversell=True)
            )
            await session.commit()

    async def test_volume_a_representative_sold_is_not_free_for_a_share(self) -> None:
        await self.sell(self.parent, 190)
        with self.assertRaises(ShareError):
            await self.set_share(11, 20)
        self.assertTrue((await self.set_share(10, 20)).applied)

    async def test_the_owner_cannot_raise_a_share_from_sold_volume_either(self) -> None:
        await self.set_share(10, 20)
        await self.sell(self.parent, 185)
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, self.child.profile_id)
            with self.assertRaises(ValueError):
                await admin_adjust_reseller_subscription(session, profile, extra_gb=50)
        self.assertEqual((await self.total("sub")).gb, 10)


class MigrationTests(unittest.TestCase):
    def test_it_runs_twice_and_goes_back_with_the_rows_kept(self) -> None:
        path = Path(__file__).parents[1] / "alembic/versions/0214_family_periods.py"
        spec = importlib.util.spec_from_file_location("family_periods_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            Base.metadata.create_all(conn)
            conn.execute(sa.text("INSERT INTO settings (key, value) VALUES ('kept', '1')"))
            with Operations.context(MigrationContext.configure(conn)):
                for step in (migration.downgrade, migration.downgrade, migration.upgrade, migration.upgrade):
                    step()
            present = {one["name"] for one in sa.inspect(conn).get_columns(migration.TABLE)}
            self.assertLessEqual({column.name for column in migration._columns()}, present)
            self.assertEqual(conn.scalar(sa.text("SELECT value FROM settings WHERE key = 'kept'")), "1")
