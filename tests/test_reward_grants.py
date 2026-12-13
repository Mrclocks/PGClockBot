"""Invite gifts of volume or days: issued once, usable after the hold, applied once, reviewed when unknown."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, Order, OrderStatus, Plan, RewardGrant, UserService
from app.services.pasarguard import PasarGuardError
from app.services.referral_gift_settings import (
    DEFAULTS,
    GiftSide,
    ReferralGiftSettings,
    load_settings,
    referral_gift_scope,
    save_settings,
    settings_from_form,
)
from app.services.referral_gifts import gift_for_order
from app.services.reward_grant_apply import GiftInReview, apply_grant, usable_services
from app.services.reward_grant_review import OUTCOME_APPLIED, OUTCOME_RETURNED, grant_counts, resolve_grant
from app.services.reward_grants import (
    available_text,
    cancel_order_grants,
    expire_grants,
    list_customer_grants,
    mature_grants,
)
from app.services.service_addons import PanelWriteUnknown
from app.services.service_cancellations import lock_service_mutation
from app.services.staff_audit import StaffActor
from app.services.users import set_setting
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
SHOP_A, SHOP_B, REFERRER, BUYER, STRANGER = 5, 6, 8, 9, 10
PLAN, TRIAL_PLAN = 3, 4
REFERRER_SERVICE, BUYER_SERVICE, UNLIMITED_SERVICE, OTHER_SHOP_SERVICE = 40, 41, 42, 43
GB = 1024**3
APPLY = "app.services.reward_grant_apply.apply_gift_to_service"
ACTOR = StaffActor(shop_id=SHOP_A, kind="shop_owner", user_id=SHOP_A, label="owner")

ON = ReferralGiftSettings(
    enabled=True, inviter=GiftSide("volume", 5), invitee=GiftSide("duration", 7),
    min_order_amount=50_000, hold_hours=48, expire_days=30, monthly_cap=10,
)


class SettingsFormTests(unittest.TestCase):
    def form(self, **values: object) -> dict[str, object]:
        base: dict[str, object] = {
            "enabled": "1", "inviter_kind": "volume", "inviter_amount": "5", "invitee_kind": "duration",
            "invitee_amount": "7", "min_order": "50000", "hold_hours": "48", "expire_days": "30", "monthly_cap": "10",
        }
        base.update(values)
        return base

    def test_valid_form_is_read_with_persian_digits(self) -> None:
        settings = settings_from_form(self.form(inviter_amount="۵"))
        self.assertEqual(settings, ON)

    def test_out_of_range_and_non_numbers_are_refused(self) -> None:
        cases = {"inviter_amount": "501", "invitee_amount": "366", "hold_hours": "-1", "expire_days": "0",
                 "monthly_cap": "abc", "min_order": "nan"}
        for key, raw in cases.items():
            with self.subTest(key=key), self.assertRaises(ValueError):
                settings_from_form(self.form(**{key: raw}))

    def test_switching_on_before_choosing_a_gift_is_saved_but_gives_nothing(self) -> None:
        # The page's switch submits the form at once, before the amounts are typed.
        settings = settings_from_form(self.form(inviter_amount="0", invitee_amount="0"))
        self.assertTrue(settings.enabled)
        self.assertFalse(settings.gives_anything)

    def test_unknown_kind_falls_back_to_volume(self) -> None:
        self.assertEqual(settings_from_form(self.form(inviter_kind="money")).inviter.kind, "volume")

    def test_scope_needs_the_permission_and_a_shop(self) -> None:
        with self.assertRaises(PermissionError):
            referral_gift_scope({"role": "reseller", "bot_user_id": SHOP_A, "perms": "cashback"})


class GiftCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=SHOP_A, telegram_id=5, referral_code="a", role="reseller"),
                BotUser(id=SHOP_B, telegram_id=6, referral_code="b", role="reseller"),
                BotUser(id=REFERRER, telegram_id=8, referral_code="r", referral_shop_id=SHOP_A),
                BotUser(id=STRANGER, telegram_id=10, referral_code="s"),
            ])
            await session.flush()
            session.add(BotUser(id=BUYER, telegram_id=9, referral_code="c", referred_by_id=REFERRER,
                                referral_shop_id=SHOP_A))
            session.add_all([
                Plan(id=PLAN, name="plan", price=100_000, owner_reseller_id=SHOP_A),
                Plan(id=TRIAL_PLAN, name="trial", price=0, owner_reseller_id=SHOP_A, is_trial=True),
            ])
            await session.flush()
            for n in range(1, 4):
                session.add(Order(id=n, user_id=BUYER, plan_id=PLAN, amount=100_000, reseller_id=SHOP_A,
                                  status=OrderStatus.DELIVERED.value, payment_method="card"))
            synced = {"quota_synced_at": NOW, "quota_expire_at": NOW + timedelta(days=20)}
            session.add_all([
                UserService(id=REFERRER_SERVICE, bot_user_id=REFERRER, plan_id=PLAN, pg_user_id=700,
                            pg_username="ref", shop_id=SHOP_A, quota_data_limit_bytes=10 * GB, **synced),
                UserService(id=BUYER_SERVICE, bot_user_id=BUYER, plan_id=PLAN, pg_user_id=701,
                            pg_username="buy", shop_id=SHOP_A, quota_data_limit_bytes=10 * GB, **synced),
                UserService(id=UNLIMITED_SERVICE, bot_user_id=REFERRER, plan_id=PLAN, pg_user_id=702,
                            pg_username="unl", shop_id=SHOP_A, quota_data_limit_bytes=0, **synced),
                UserService(id=OTHER_SHOP_SERVICE, bot_user_id=REFERRER, plan_id=PLAN, pg_user_id=703,
                            pg_username="oth", shop_id=SHOP_B, quota_data_limit_bytes=10 * GB, **synced),
            ])
            await session.commit()
            await save_settings(session, SHOP_A, ON)
        notices = patch("app.services.reward_grants.send_wallet_notices", AsyncMock())
        self.notices = notices.start()
        self.addCleanup(notices.stop)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def gift(self, order_id: int, at: datetime = NOW) -> list[RewardGrant]:
        async with self.Session() as session:
            return await gift_for_order(session, await session.get(Order, order_id), now=at)

    async def grants(self) -> list[RewardGrant]:
        async with self.Session() as session:
            return list((await session.scalars(select(RewardGrant).order_by(RewardGrant.id))).all())

    async def grant_of(self, user_id: int) -> RewardGrant:
        return next(g for g in await self.grants() if g.user_id == user_id)

    async def ready(self) -> dict[int, int]:
        """Issue order 1's gifts and make them usable; returns {user id: grant id}."""
        await self.gift(1)
        async with self.Session() as session:
            await mature_grants(session, now=NOW + timedelta(hours=49))
        return {g.user_id: g.id for g in await self.grants()}

    async def apply(self, grant_id: int, service_id: int = REFERRER_SERVICE, *, user_id: int = REFERRER,
                    shop_id: int | None = SHOP_A, at: datetime = NOW + timedelta(days=3)) -> RewardGrant:
        async with self.Session() as session:
            return await apply_grant(session, user_id=user_id, shop_id=shop_id, grant_id=grant_id,
                                     service_id=service_id, now=at)

    async def update_order(self, order_id: int, **values: object) -> None:
        async with self.Session() as session:
            order = await session.get(Order, order_id)
            for key, value in values.items():
                setattr(order, key, value)
            await session.commit()


class IssueTests(GiftCase):
    async def test_first_purchase_gives_each_side_its_gift_once(self) -> None:
        await self.gift(1)
        await self.gift(1)
        grants = await self.grants()
        by_user = {g.user_id: g for g in grants}
        self.assertEqual(len(grants), 2)
        self.assertEqual((by_user[REFERRER].kind, by_user[REFERRER].amount), ("volume", 5))
        self.assertEqual((by_user[BUYER].kind, by_user[BUYER].amount), ("duration", 7))
        self.assertEqual({g.status for g in grants}, {"pending"})
        self.assertEqual(by_user[REFERRER].available_at, NOW + timedelta(hours=48))
        self.assertEqual(by_user[REFERRER].expires_at, NOW + timedelta(hours=48, days=30))

    async def test_concurrent_deliveries_issue_one_gift_per_side(self) -> None:
        await asyncio.gather(*(self.gift(1) for _ in range(4)), return_exceptions=True)
        self.assertEqual(len(await self.grants()), 2)

    async def test_later_purchases_give_nothing(self) -> None:
        self.assertEqual(await self.gift(2), [])
        self.assertEqual(await self.grants(), [])

    async def test_purchase_below_the_minimum_gives_nothing(self) -> None:
        await self.update_order(1, amount=40_000)
        self.assertEqual(await self.gift(1), [])

    async def test_trial_unpaid_renewal_and_other_shop_purchases_give_nothing(self) -> None:
        for values in ({"plan_id": TRIAL_PLAN}, {"status": OrderStatus.PAID.value}, {"note": "renew:40"},
                       {"reseller_id": SHOP_B}):
            with self.subTest(values=values):
                original = {"plan_id": PLAN, "status": OrderStatus.DELIVERED.value, "note": None,
                            "reseller_id": SHOP_A}
                await self.update_order(1, **values)
                self.assertEqual(await self.gift(1), [])
                await self.update_order(1, **original)

    async def test_switched_off_shop_gives_nothing(self) -> None:
        async with self.Session() as session:
            await save_settings(session, SHOP_A, DEFAULTS)
        self.assertEqual(await self.gift(1), [])

    async def test_customer_who_invited_themselves_gets_nothing(self) -> None:
        async with self.Session() as session:
            (await session.get(BotUser, BUYER)).referred_by_id = BUYER
            await session.commit()
        self.assertEqual(await self.gift(1), [])

    async def test_inviter_monthly_cap_stops_only_the_inviters_gift(self) -> None:
        async with self.Session() as session:
            await save_settings(session, SHOP_A, replace(ON, monthly_cap=1))
            session.add(RewardGrant(shop_id=SHOP_A, user_id=REFERRER, source="referral_inviter", issue_key="earlier",
                                    kind="volume", amount=5, status="applied", available_at=NOW,
                                    expires_at=NOW, created_at=NOW - timedelta(hours=1)))
            await session.commit()
        await self.gift(1)
        self.assertEqual([(g.user_id, g.source) for g in await self.grants() if g.issue_key != "earlier"],
                         [(BUYER, "referral_invitee")])

    async def test_hold_is_never_shorter_than_the_cancellation_window(self) -> None:
        async with self.Session() as session:
            await set_setting(session, "service_cancel_window_days", "5", reseller_id=SHOP_A)
            await session.commit()
        await self.gift(1)
        self.assertEqual((await self.grant_of(REFERRER)).available_at, NOW + timedelta(days=5))

    async def test_settings_are_per_shop(self) -> None:
        async with self.Session() as session:
            self.assertEqual(await load_settings(session, SHOP_A), ON)
            self.assertEqual(await load_settings(session, SHOP_B), DEFAULTS)


class LifecycleTests(GiftCase):
    async def test_gift_becomes_usable_after_the_hold_and_owner_is_told_once(self) -> None:
        await self.gift(1)
        async with self.Session() as session:
            self.assertEqual(await mature_grants(session, now=NOW + timedelta(hours=47)), 0)
            self.assertEqual(await mature_grants(session, now=NOW + timedelta(hours=49)), 2)
            self.assertEqual(await mature_grants(session, now=NOW + timedelta(hours=50)), 0)
        self.assertEqual({g.status for g in await self.grants()}, {"available"})
        self.notices.assert_awaited_once()
        self.assertEqual(sorted(user for user, _text in self.notices.await_args.args[2]), [REFERRER, BUYER])

    async def test_unused_gift_expires_after_its_deadline(self) -> None:
        await self.ready()
        async with self.Session() as session:
            self.assertEqual(await expire_grants(session, now=NOW + timedelta(days=31)), 0)
            self.assertEqual(await expire_grants(session, now=NOW + timedelta(days=33)), 2)
        self.assertEqual({g.status for g in await self.grants()}, {"expired"})

    async def test_void_cancels_unused_gifts_but_not_an_applied_one(self) -> None:
        ids = await self.ready()
        with patch(APPLY, AsyncMock()):
            await self.apply(ids[REFERRER])
        async with self.Session() as session:
            self.assertEqual(await cancel_order_grants(session, [1], reason="void"), 1)
            self.assertEqual(await cancel_order_grants(session, [1], reason="void"), 0)
        statuses = {g.user_id: g.status for g in await self.grants()}
        self.assertEqual(statuses, {REFERRER: "applied", BUYER: "cancelled"})

    async def test_customer_list_shows_only_their_open_gifts_in_this_shop(self) -> None:
        ids = await self.ready()
        async with self.Session() as session:
            mine = await list_customer_grants(session, user_id=REFERRER, shop_id=SHOP_A)
            elsewhere = await list_customer_grants(session, user_id=REFERRER, shop_id=SHOP_B)
            stranger = await list_customer_grants(session, user_id=STRANGER, shop_id=SHOP_A)
        self.assertEqual([g.id for g in mine], [ids[REFERRER]])
        self.assertEqual((elsewhere, stranger), ([], []))

    async def test_available_notice_names_the_gift_and_escapes_nothing_unsafe(self) -> None:
        await self.ready()
        text = available_text(await self.grant_of(REFERRER))
        self.assertIn("۵ گیگابایت", text)
        self.assertIn("هدیه‌های من", text)


class ApplyTests(GiftCase):
    async def test_gift_is_applied_once_with_its_own_charge_key(self) -> None:
        ids = await self.ready()
        with patch(APPLY, AsyncMock()) as panel:
            grant = await self.apply(ids[REFERRER])
            again = await self.apply(ids[REFERRER])
        self.assertEqual((grant.status, grant.target_service_id, again.status), ("applied", REFERRER_SERVICE, "applied"))
        panel.assert_awaited_once()
        kwargs = panel.await_args.kwargs
        self.assertEqual((kwargs["kind"], kwargs["amount"], kwargs["shop_id"], kwargs["change_key"]),
                         ("volume", 5, SHOP_A, f"gift:{ids[REFERRER]}:1"))

    async def test_concurrent_taps_call_the_panel_once(self) -> None:
        ids = await self.ready()

        async def slow(*_args: object, **_kwargs: object) -> None:
            await asyncio.sleep(0.05)

        with patch(APPLY, AsyncMock(side_effect=slow)) as panel:
            results = await asyncio.gather(*(self.apply(ids[REFERRER]) for _ in range(4)), return_exceptions=True)
        self.assertEqual(panel.await_count, 1)
        self.assertTrue(any(isinstance(r, RewardGrant) for r in results))
        self.assertEqual((await self.grant_of(REFERRER)).status, "applied")

    async def test_another_customer_or_shop_cannot_use_the_gift(self) -> None:
        ids = await self.ready()
        with patch(APPLY, AsyncMock()) as panel:
            with self.assertRaises(ValueError):
                await self.apply(ids[REFERRER], BUYER_SERVICE, user_id=BUYER)
            with self.assertRaises(ValueError):
                await self.apply(ids[REFERRER], shop_id=SHOP_B)
            with self.assertRaises(ValueError):
                await self.apply(ids[BUYER], REFERRER_SERVICE, user_id=BUYER)
            with self.assertRaises(ValueError):
                await self.apply(ids[REFERRER], OTHER_SHOP_SERVICE)
        panel.assert_not_awaited()
        self.assertEqual({g.status for g in await self.grants()}, {"available"})

    async def test_pending_expired_and_unlimited_are_refused_before_the_panel(self) -> None:
        await self.gift(1)
        grant_id = (await self.grant_of(REFERRER)).id
        with patch(APPLY, AsyncMock()) as panel:
            with self.assertRaises(ValueError):
                await self.apply(grant_id, at=NOW + timedelta(hours=1))
            async with self.Session() as session:
                await mature_grants(session, now=NOW + timedelta(hours=49))
            with self.assertRaises(ValueError):
                await self.apply(grant_id, UNLIMITED_SERVICE)
            with self.assertRaises(ValueError):
                await self.apply(grant_id, at=NOW + timedelta(days=40))
        panel.assert_not_awaited()

    async def test_refusal_before_the_write_gives_the_gift_back(self) -> None:
        ids = await self.ready()
        with patch(APPLY, AsyncMock(side_effect=ValueError("ظرفیت کافی نیست"))):
            with self.assertRaisesRegex(ValueError, "ظرفیت"):
                await self.apply(ids[REFERRER])
        grant = await self.grant_of(REFERRER)
        self.assertEqual((grant.status, grant.target_service_id), ("available", None))

    async def test_panel_refusal_gives_the_gift_back_with_a_safe_message(self) -> None:
        ids = await self.ready()
        with patch(APPLY, AsyncMock(side_effect=PasarGuardError("PUT failed (422)", 422, "secret detail"))):
            with self.assertRaises(ValueError) as caught:
                await self.apply(ids[REFERRER])
        self.assertNotIn("secret", str(caught.exception))
        self.assertEqual((await self.grant_of(REFERRER)).status, "available")

    async def test_unknown_panel_outcome_goes_to_review_and_is_never_repeated(self) -> None:
        ids = await self.ready()
        with patch(APPLY, AsyncMock(side_effect=PanelWriteUnknown("timeout"))) as panel:
            with self.assertRaises(GiftInReview):
                await self.apply(ids[REFERRER])
            with self.assertRaises(ValueError):
                await self.apply(ids[REFERRER])
        self.assertEqual(panel.await_count, 1)
        grant = await self.grant_of(REFERRER)
        self.assertEqual((grant.status, grant.target_service_id), ("review", REFERRER_SERVICE))

    async def test_gift_in_review_blocks_other_quota_changes_of_the_service(self) -> None:
        ids = await self.ready()
        with patch(APPLY, AsyncMock(side_effect=PanelWriteUnknown("timeout"))):
            with self.assertRaises(GiftInReview):
                await self.apply(ids[REFERRER])
        async with self.Session() as session:
            with self.assertRaisesRegex(ValueError, "تغییر دیگری"):
                await lock_service_mutation(session, REFERRER_SERVICE)

    async def test_pending_order_change_on_the_service_refuses_the_gift(self) -> None:
        ids = await self.ready()
        async with self.Session() as session:
            session.add(Order(id=9, user_id=REFERRER, amount=1000, reseller_id=SHOP_A, service_id=REFERRER_SERVICE,
                              status=OrderStatus.DELIVERING.value, service_mutation_pending=True, note="renew:40"))
            await session.commit()
        with patch(APPLY, AsyncMock()) as panel, self.assertRaises(ValueError):
            await self.apply(ids[REFERRER])
        panel.assert_not_awaited()
        self.assertEqual((await self.grant_of(REFERRER)).status, "available")

    async def test_service_choices_leave_out_unlimited_and_other_shop_services(self) -> None:
        await self.ready()
        async with self.Session() as session:
            choices = await usable_services(session, await self.grant_of(REFERRER))
        self.assertEqual([s.id for s in choices], [REFERRER_SERVICE])


class PanelEngineTests(GiftCase):
    """The real pack engine under the gift: what the panel answer means for the grant."""

    async def apply_with_panel(self, modify: AsyncMock) -> tuple[RewardGrant, AsyncMock]:
        ids = await self.ready()
        panel = SimpleNamespace(
            get_user_by_id=AsyncMock(return_value={"data_limit": 10 * GB, "status": "active"}),
            modify_user_by_id=modify,
        )
        with patch("app.services.pasarguard.get_pg_for_reseller", AsyncMock(return_value=panel)):
            try:
                await self.apply(ids[REFERRER])
            except ValueError:
                pass
        return await self.grant_of(REFERRER), modify

    async def test_success_adds_the_gift_to_the_live_limit(self) -> None:
        grant, modify = await self.apply_with_panel(AsyncMock(return_value={}))
        self.assertEqual(grant.status, "applied")
        self.assertEqual(modify.await_args.args[1]["data_limit"], 15 * GB)
        async with self.Session() as session:
            service = await session.get(UserService, REFERRER_SERVICE)
            self.assertEqual(service.quota_data_limit_bytes, 15 * GB)

    async def test_timeout_and_server_errors_go_to_review(self) -> None:
        for error in (httpx.ReadTimeout("slow"), PasarGuardError("PUT failed (502)", 502, "")):
            with self.subTest(error=type(error).__name__):
                grant, _modify = await self.apply_with_panel(AsyncMock(side_effect=error))
                self.assertEqual(grant.status, "review")
                async with self.Session() as session:
                    await session.execute(sa.delete(RewardGrant))
                    await session.commit()

    async def test_clear_panel_refusal_gives_the_gift_back(self) -> None:
        grant, _modify = await self.apply_with_panel(AsyncMock(side_effect=PasarGuardError("PUT failed (422)", 422, "")))
        self.assertEqual((grant.status, grant.target_service_id), ("available", None))


class ReviewTests(GiftCase):
    async def in_review(self) -> int:
        ids = await self.ready()
        with patch(APPLY, AsyncMock(side_effect=PanelWriteUnknown("timeout"))):
            with self.assertRaises(GiftInReview):
                await self.apply(ids[REFERRER])
        return ids[REFERRER]

    async def resolve(self, grant_id: int, outcome: str, shop_id: int | None = SHOP_A) -> None:
        async with self.Session() as session:
            await resolve_grant(session, shop_id, grant_id, outcome=outcome, actor=ACTOR,
                                now=NOW + timedelta(days=40))

    async def test_staff_can_seal_a_gift_the_panel_shows_applied(self) -> None:
        grant_id = await self.in_review()
        await self.resolve(grant_id, OUTCOME_APPLIED)
        self.assertEqual((await self.grant_of(REFERRER)).status, "applied")
        with self.assertRaises(ValueError):
            await self.resolve(grant_id, OUTCOME_RETURNED)

    async def test_returned_gift_is_usable_again_with_a_grace_period(self) -> None:
        grant_id = await self.in_review()
        await self.resolve(grant_id, OUTCOME_RETURNED)
        grant = await self.grant_of(REFERRER)
        self.assertEqual((grant.status, grant.target_service_id), ("available", None))
        self.assertEqual(grant.expires_at, NOW + timedelta(days=43))

    async def test_another_shop_cannot_decide_and_nothing_else_can_be_decided(self) -> None:
        grant_id = await self.in_review()
        with self.assertRaises(ValueError):
            await self.resolve(grant_id, OUTCOME_APPLIED, shop_id=SHOP_B)
        buyer_grant = (await self.grant_of(BUYER)).id
        with self.assertRaises(ValueError):
            await self.resolve(buyer_grant, OUTCOME_APPLIED)
        self.assertEqual((await self.grant_of(REFERRER)).status, "review")

    async def test_counts_include_interrupted_applications(self) -> None:
        await self.in_review()
        async with self.Session() as session:
            counts = await grant_counts(session, SHOP_A, now=NOW + timedelta(days=3))
            other = await grant_counts(session, SHOP_B, now=NOW + timedelta(days=3))
        self.assertEqual((counts["review"], counts["available"]), (1, 1))
        self.assertEqual(sum(other.values()), 0)


class MigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade(self) -> None:
        path = ROOT / "alembic/versions/0168_reward_grants.py"
        spec = importlib.util.spec_from_file_location("reward_grants_migration", path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE bot_users (id INTEGER PRIMARY KEY)"))
            for step in (module.upgrade, module.upgrade):
                with Operations.context(MigrationContext.configure(conn)):
                    step()
            indexes = {i["name"] for i in sa.inspect(conn).get_indexes("reward_grants")}
            self.assertIn("uq_reward_grants_service_in_flight", indexes)
            with Operations.context(MigrationContext.configure(conn)):
                module.downgrade()
            self.assertFalse(sa.inspect(conn).has_table("reward_grants"))


if __name__ == "__main__":
    unittest.main()
