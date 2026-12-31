"""How many trials a customer may take, how long they wait, and that a reset or a failure never gives two."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, text

from app.db.models import OrderStatus, TrialClaim, UserService
from app.services.orders import DeliveryAttempt, create_order, settle_failed_free_delivery
from app.services.trial_claims import claim_trial
from app.services.trial_limits import normalize_trial_quota_form
from app.services.trial_offer import catalog_shows_trial, offerable_trial_plans
from app.services.trial_quota import trial_allowance, trial_rules
from app.services.trial_user_actions import reset_trials
from app.services.user_risk import parse_risk_flags, refresh_user_risk
from app.services.users import set_setting
from tests.postgres_support import scoped_sync_engine
from tests.trial_users_support import TrialUsersTestCase

DAY = timedelta(days=1)
ADMIN = {"role": "admin"}
MIGRATION = Path(__file__).resolve().parents[1] / "alembic/versions/0222_trial_quota.py"


def rules(limit: int, days: int = 7, **extra: str) -> dict[str, str]:
    return {"trial_enabled": "1", "trial_limit_per_user": str(limit), "trial_interval_days": str(days), **extra}


class QuotaCase(TrialUsersTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.now = datetime.now(timezone.utc)
        async with self.Session() as session:
            self.trial_plan = await session.merge(self.trial_plan)
            self.trial_plan.is_active = True
            self.buyer = await self._user(session, 501)
            self.other = await self._user(session, 502)
            await session.commit()

    async def take(self, settings, *, at: datetime | None = None, shop_id=None, phone=None, user=None) -> TrialClaim:
        async with self.Session() as session:
            claim = await claim_trial(
                session, user_id=(user or self.buyer).id, shop_id=shop_id, settings=settings, phone_hash=phone,
                now=at or self.now,
            )
            await session.commit()
            return claim

    async def claim(self, user=None) -> TrialClaim | None:
        async with self.Session() as session:
            return await session.scalar(select(TrialClaim).where(TrialClaim.user_id == (user or self.buyer).id))

    async def deliver_trial(self, *, ends: datetime | None, synced: bool = True, taken: datetime | None = None) -> None:
        async with self.Session() as session:
            service = UserService(
                bot_user_id=self.buyer.id, plan_id=self.trial_plan.id, pg_user_id=1, pg_username="t",
                quota_status="active", quota_synced_at=self.now if synced else None, quota_expire_at=ends,
            )
            session.add(service)
            await session.flush()
            await self._take_trial(session, self.buyer, service=service, at=taken or self.now - 10 * DAY)
            await session.commit()


class QuotaTests(QuotaCase):
    def test_unreadable_settings_fall_back_and_numbers_stay_in_range(self) -> None:
        for raw, expected in (({}, (1, 30)), (rules(0, 0), (1, 1)), (rules(99, 9999), (10, 365)),
                              ({"trial_limit_per_user": "x", "trial_interval_days": "-3"}, (1, 30))):
            with self.subTest(raw=raw):
                parsed = trial_rules(raw)
                self.assertEqual((parsed.limit, parsed.interval.days), expected)
        form = {"trial_limit_per_user": "500", "trial_interval_days": "", "other": "500"}
        normalize_trial_quota_form(form)
        self.assertEqual(form, {"trial_limit_per_user": "10", "trial_interval_days": "30", "other": "500"})

    async def test_one_trial_stays_one_trial_by_default(self) -> None:
        await self.take({})
        with self.assertRaisesRegex(ValueError, "قبلاً دریافت"):
            await self.take({}, at=self.now + 400 * DAY)

    async def test_the_next_trial_waits_and_the_limit_ends_it(self) -> None:
        settings = rules(2)
        await self.take(settings)
        with self.assertRaisesRegex(ValueError, "تست بعدی شما از .* فعال می‌شود"):
            await self.take(settings, at=self.now + 7 * DAY - timedelta(seconds=1))
        await self.take(settings, at=self.now + 7 * DAY)
        self.assertEqual((await self.claim()).used_count, 2)
        with self.assertRaisesRegex(ValueError, "۲ از ۲"):
            await self.take(settings, at=self.now + 100 * DAY)

    async def test_two_taps_take_one_trial(self) -> None:
        settings = rules(5)
        for round_no in range(3):
            at = self.now + round_no * 7 * DAY
            results = await asyncio.gather(*(self.take(settings, at=at) for _ in range(4)), return_exceptions=True)
            self.assertEqual(sum(isinstance(r, TrialClaim) for r in results), 1)
            self.assertTrue(all(isinstance(r, TrialClaim | ValueError) for r in results), results)
            self.assertEqual((await self.claim()).used_count, round_no + 1)

    async def test_each_shop_counts_its_own_trials(self) -> None:
        await self.take({}, shop_id=self.shop_a.id)
        await self.take({}, shop_id=self.shop_b.id)
        with self.assertRaises(ValueError):
            await self.take({}, shop_id=self.shop_a.id)

    async def test_the_first_number_stays_locked_to_its_account(self) -> None:
        settings = rules(3)
        await self.take(settings, phone="a" * 64)
        await self.take(settings, phone="b" * 64, at=self.now + 7 * DAY)
        self.assertEqual((await self.claim()).phone_hash, "a" * 64)
        with self.assertRaisesRegex(ValueError, "قبلاً دریافت"):
            await self.take(settings, phone="a" * 64, user=self.other)

    async def test_a_running_trial_blocks_the_next_one_even_after_the_wait(self) -> None:
        settings = rules(3)
        await self.deliver_trial(ends=self.now + DAY)
        await self.take_past(10)
        with self.assertRaisesRegex(ValueError, "هنوز فعال"):
            await self.take(settings)

    async def test_a_trial_never_read_from_the_panel_blocks_only_for_its_own_length(self) -> None:
        # The trial plan lasts as many days as ``trial_plan.duration_days`` says.
        length = self.trial_plan.duration_days * DAY
        await self.deliver_trial(ends=None, synced=False, taken=self.now)
        async with self.Session() as session:
            for at, running in ((self.now, True), (self.now + length + DAY, False)):
                state = await trial_allowance(session, user_id=self.buyer.id, shop_id=None, settings=rules(3), now=at)
                self.assertEqual(state.is_running, running)

    async def take_past(self, days: int) -> None:
        async with self.Session() as session:
            at = self.now - days * DAY
            session.add(TrialClaim(user_id=self.buyer.id, shop_key="platform", created_at=at, last_claimed_at=at))
            await session.commit()

    async def test_a_trial_gone_from_the_panel_or_renewed_with_a_plan_is_over(self) -> None:
        settings = rules(3, trial_for_service_owners="1")
        cases = {"panel_missing_at": self.now, "plan_id": self.paid_plan.id}
        await self.deliver_trial(ends=self.now + 20 * DAY)
        for field, value in cases.items():
            with self.subTest(field=field):
                async with self.Session() as session:
                    service = await session.scalar(select(UserService))
                    before = getattr(service, field)
                    state = await trial_allowance(session, user_id=self.buyer.id, shop_id=None, settings=settings)
                    self.assertTrue(state.is_running)
                    setattr(service, field, value)
                    await session.commit()
                    state = await trial_allowance(session, user_id=self.buyer.id, shop_id=None, settings=settings)
                    self.assertFalse(state.is_running)
                    setattr(service, field, before)
                    await session.commit()

    async def test_resets_at_the_same_moment_open_one_trial_and_count_it_once(self) -> None:
        async with self.Session() as session:
            await self._take_trial(session, self.buyer)
            session.add(TrialClaim(user_id=self.buyer.id, shop_key="platform"))
            await session.commit()

        async def reset() -> int:
            async with self.Session() as session:
                return (await reset_trials(session, staff=ADMIN, shop_id=None, user_ids=[self.buyer.id])).reset

        self.assertEqual(sum(await asyncio.gather(*(reset() for _ in range(6)))), 1)

    async def test_someone_who_bought_is_refused_without_a_service(self) -> None:
        async with self.Session() as session:
            await self._buy(session, self.buyer)
            await session.commit()
        with self.assertRaisesRegex(ValueError, "خریدی نکرده"):
            await self.take(rules(3))
        await self.take(rules(3, trial_for_service_owners="1"))

    async def test_the_offer_comes_back_when_the_wait_is_over(self) -> None:
        settings = rules(2, trial_show_claimed="0")
        await self.take_past(3)
        async with self.Session() as session:
            self.assertEqual(await offerable_trial_plans(session, settings, self.buyer.id), [])
            self.assertFalse(await catalog_shows_trial(session, settings, self.buyer.id))
            sooner = rules(2, 3, trial_show_claimed="0")
            self.assertEqual(len(await offerable_trial_plans(session, sooner, self.buyer.id)), 1)

    async def test_a_failed_trial_is_returned_once_and_only_its_own(self) -> None:
        await self.take_past(10)
        async with self.Session() as session:
            for key, value in rules(2).items():
                await set_setting(session, key, value)
            order = await create_order(session, user_id=self.buyer.id, plan_id=self.trial_plan.id)
            self.assertEqual((await self.claim()).used_count, 2)
            for _ in range(2):
                order.status = OrderStatus.PAID.value
                await session.commit()
                await settle_failed_free_delivery(session, order, attempt=DeliveryAttempt(), error="refused")
            claim = await self.claim()
            self.assertEqual((claim.used_count, claim.last_claimed_at, claim.order_id), (1, None, None))
            await create_order(session, user_id=self.buyer.id, plan_id=self.trial_plan.id)

    async def test_a_reset_opens_one_trial_and_a_second_tap_adds_none(self) -> None:
        async with self.Session() as session:
            await set_setting(session, "trial_limit_per_user", "3")
            await self._take_trial(session, self.buyer)
            session.add(TrialClaim(user_id=self.buyer.id, shop_key="platform", used_count=3, phone_hash="a" * 64))
            await session.commit()
        for expected in (1, 0):
            async with self.Session() as session:
                self.assertEqual(
                    (await reset_trials(session, staff=ADMIN, shop_id=None, user_ids=[self.buyer.id])).reset, expected
                )
            claim = await self.claim()
            self.assertEqual((claim.used_count, claim.last_claimed_at, claim.phone_hash), (2, None, "a" * 64))
        await self.take(rules(3))
        with self.assertRaisesRegex(ValueError, "۳ از ۳"):
            await self.take(rules(3), at=self.now + 100 * DAY)

    async def test_a_reset_leaves_out_a_trial_that_is_still_being_delivered(self) -> None:
        async with self.Session() as session:
            await self._take_trial(session, self.buyer)
            order = await self._order(session, self.buyer, self.trial_plan, status=OrderStatus.PAID.value)
            session.add(TrialClaim(user_id=self.buyer.id, shop_key="platform", order_id=order.id))
            await session.commit()
            self.assertEqual((await reset_trials(session, staff=ADMIN, shop_id=None, user_ids=[self.buyer.id])).reset, 0)
        with self.assertRaisesRegex(ValueError, "آماده‌سازی"):
            await self.take(rules(5), at=self.now + 100 * DAY)

    async def test_the_risk_mark_needs_more_trials_than_the_shop_allows(self) -> None:
        async with self.Session() as session:
            await self._order(session, self.buyer, self.trial_plan, status=OrderStatus.CANCELLED.value)
            for _ in range(2):
                await self._take_trial(session, self.buyer)
            await session.commit()
            buyer = await session.merge(self.buyer)
            for limit, marked in (("2", False), ("1", True)):
                await set_setting(session, "trial_limit_per_user", limit)
                await refresh_user_risk(session, buyer)
                self.assertEqual("multi_trial" in parse_risk_flags(buyer.risk_flags), marked, limit)


class TrialQuotaMigrationTests(unittest.TestCase):
    def test_upgrade_repeat_and_downgrade_keep_the_claims(self) -> None:
        spec = importlib.util.spec_from_file_location("trial_quota_migration", MIGRATION)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        rows = text("SELECT id, used_count, last_claimed_at = created_at FROM trial_claims ORDER BY id")
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE trial_claims (id INTEGER PRIMARY KEY, created_at TIMESTAMPTZ NOT NULL)"))
            conn.execute(text("INSERT INTO trial_claims VALUES (1, '2026-01-01'), (2, '2026-02-01')"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                self.assertEqual(conn.execute(rows).all(), [(1, 1, True), (2, 1, True)])
                conn.execute(text("UPDATE trial_claims SET last_claimed_at = NULL, used_count = 0 WHERE id = 2"))
                migration.upgrade()
                self.assertEqual(conn.execute(rows).all(), [(1, 1, True), (2, 0, None)], "a lifted wait stays lifted")
                migration.downgrade()
                migration.downgrade()
                self.assertEqual([c["name"] for c in sa.inspect(conn).get_columns("trial_claims")], ["id", "created_at"])
                # Without a counter any row means «used», so an open trial has none.
                self.assertEqual(conn.execute(text("SELECT id FROM trial_claims")).scalars().all(), [1])
                migration.upgrade()
        engine.dispose()
