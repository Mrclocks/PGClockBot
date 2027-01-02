"""A service gift: a new service of one of the shop's plans, delivered once through a zero-amount order."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.cashback_pages import rule_from_form
from app.api.miniapp_gifts import register_miniapp_gifts
from app.db.models import (
    Base,
    BotUser,
    DeliveryFailure,
    LoyaltyReward,
    Order,
    OrderStatus,
    Payment,
    PaymentStatus,
    Plan,
    RewardGrant,
    Role,
    ShopPoints,
)
from app.services.cashback import MODE_SERVICE
from app.services.cashback_rules import save_rule
from app.services.gift_codes import check_first_purchase
from app.services.gift_plans import GIFT_ORDER_METHOD, gift_plan, gift_plan_choices
from app.services.loyalty import redeem_reward
from app.services.miniapp_shop import MiniScope
from app.services.lucky_wheel import spin, upsert_prize
from app.services.paid_order_recovery import due_failure_ids, recover_one
from app.services.pasarguard import PasarGuardError
from app.services.prize_gifts import PRIZE_SERVICE, PrizeOutcome, issue_prize_gift, staff_prize_value
from app.services.referral_gift_settings import KIND_SERVICE, gift_side
from app.services.reward_grant_apply import GiftInReview, apply_grant
from app.services.reward_grant_review import OUTCOME_APPLIED, resolve_grant
from app.services.reward_grants import GrantRequest, GrantStatus, gift_terms, issue_grant
from app.services.service_gift_delivery import RETRY_MESSAGE, claim_service_gift, sync_service_gifts
from app.services.users import clear_settings_cache, reset_shop_reseller_id, set_setting, set_shop_reseller_id
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
SHOP, OTHER_SHOP, CUSTOMER, STRANGER = 2, 3, 10, 11
PLATFORM_PLAN, TRIAL_PLAN, INACTIVE_PLAN, SHOP_PLAN, OTHER_SHOP_PLAN = 1, 2, 3, 4, 5
PRICE = 150_000
PG = "app.services.orders.get_pg"


def panel(**create: object) -> SimpleNamespace:
    result = create or {"return_value": {"id": 901, "username": "gift", "subscription_url": "https://example.com/s/1"}}
    return SimpleNamespace(create_user_from_template=AsyncMock(**result))


class ServiceGiftCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=SHOP, telegram_id=1002, referral_code="s2", role=Role.RESELLER.value),
                BotUser(id=OTHER_SHOP, telegram_id=1003, referral_code="s3", role=Role.RESELLER.value),
                BotUser(id=CUSTOMER, telegram_id=1010, referral_code="c10", role=Role.USER.value),
                BotUser(id=STRANGER, telegram_id=1011, referral_code="c11", role=Role.USER.value),
            ])
            await session.flush()
            session.add_all([
                Plan(id=PLATFORM_PLAN, name="طلایی", price=PRICE, duration_days=30, data_limit_gb=30, pg_template_id=1),
                Plan(id=TRIAL_PLAN, name="تست", price=0, pg_template_id=1, is_trial=True),
                Plan(id=INACTIVE_PLAN, name="خاموش", price=PRICE, pg_template_id=1, is_active=False),
                Plan(id=SHOP_PLAN, name="نقره‌ای", price=PRICE, pg_template_id=1, owner_reseller_id=SHOP),
                Plan(id=OTHER_SHOP_PLAN, name="برنزی", price=PRICE, pg_template_id=1, owner_reseller_id=OTHER_SHOP),
            ])
            await session.commit()
        clear_settings_cache()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()
        clear_settings_cache()

    async def add_gift(self, *, shop_id: int | None = None, plan_id: int = PLATFORM_PLAN, user_id: int = CUSTOMER,
                       key: str = "g-1", expires_in: timedelta = timedelta(days=30)) -> int:
        now = datetime.now(timezone.utc)
        async with self.Session() as session:
            grant = await issue_grant(session, GrantRequest(
                shop_id=shop_id, user_id=user_id, source="wheel", issue_key=key, kind=KIND_SERVICE, amount=1,
                available_at=now, expires_at=now + expires_in, available_now=True, plan_id=plan_id, plan_name="طلایی",
            ))
            await session.commit()
            return int(grant.id)

    async def claim(self, grant_id: int, *, pg: SimpleNamespace, user_id: int = CUSTOMER,
                    shop_id: int | None = None) -> Order:
        async with self.Session() as session:
            with patch(PG, return_value=pg):
                return await claim_service_gift(session, user_id=user_id, shop_id=shop_id, grant_id=grant_id)

    async def grant(self, grant_id: int) -> RewardGrant:
        async with self.Session() as session:
            return await session.get(RewardGrant, grant_id)

    async def orders(self) -> list[Order]:
        async with self.Session() as session:
            return list(await session.scalars(select(Order).order_by(Order.id)))


class ClaimTests(ServiceGiftCase):
    async def test_claim_delivers_one_service_through_a_zero_amount_gift_order(self) -> None:
        grant_id = await self.add_gift()
        pg = panel()
        delivered = await self.claim(grant_id, pg=pg)

        pg.create_user_from_template.assert_awaited_once()
        self.assertEqual((delivered.status, delivered.amount, delivered.discount_amount, delivered.payment_method),
                         (OrderStatus.DELIVERED.value, 0, PRICE, GIFT_ORDER_METHOD))
        gift = await self.grant(grant_id)
        self.assertEqual((gift.status, gift.order_id, gift.target_service_id),
                         (str(GrantStatus.APPLIED), delivered.id, delivered.service_id))
        async with self.Session() as session:
            payments = list(await session.scalars(select(Payment).where(Payment.order_id == delivered.id)))
        self.assertEqual([(p.amount, p.status) for p in payments], [(0, PaymentStatus.APPROVED.value)])

    async def test_a_second_tap_returns_the_same_service_without_a_panel_call(self) -> None:
        grant_id = await self.add_gift()
        first = await self.claim(grant_id, pg=panel())
        pg = panel()
        again = await self.claim(grant_id, pg=pg)
        pg.create_user_from_template.assert_not_awaited()
        self.assertEqual(again.id, first.id)
        self.assertEqual(len(await self.orders()), 1)

    async def test_concurrent_claims_create_one_service(self) -> None:
        grant_id = await self.add_gift()

        async def slow_create(*_args, **_kwargs):
            await asyncio.sleep(0.05)
            return {"id": 902, "username": "gift2", "subscription_url": "https://example.com/s/2"}

        pg = panel(side_effect=slow_create)
        # Each claim patches the panel for itself; this one keeps the fake when the claim that loses ends first.
        with patch(PG, return_value=pg):
            results = await asyncio.gather(self.claim(grant_id, pg=pg), self.claim(grant_id, pg=pg),
                                           return_exceptions=True)
        self.assertEqual(pg.create_user_from_template.await_count, 1)
        self.assertEqual(sum(isinstance(r, Order) for r in results), 1)
        self.assertTrue(all(isinstance(r, (Order, ValueError)) for r in results), results)
        self.assertEqual(len(await self.orders()), 1)

    async def test_a_gift_service_earns_no_sale_reward_and_is_not_a_first_purchase(self) -> None:
        grant_id = await self.add_gift()
        with patch("app.services.orders._reward_new_sale", AsyncMock()) as sale_rewards:
            await self.claim(grant_id, pg=panel())
        sale_rewards.assert_not_awaited()
        async with self.Session() as session:
            next_order = Order(user_id=CUSTOMER, plan_id=PLATFORM_PLAN, amount=PRICE)
            session.add(next_order)
            await session.commit()
            await check_first_purchase(session, SimpleNamespace(reseller_id=None), next_order)

    async def test_a_definite_panel_refusal_cancels_the_order_and_returns_the_gift(self) -> None:
        grant_id = await self.add_gift()
        with self.assertRaises(ValueError):
            await self.claim(grant_id, pg=panel(side_effect=PasarGuardError("bad template", status_code=422)))
        gift = await self.grant(grant_id)
        self.assertEqual((gift.status, gift.order_id), (str(GrantStatus.AVAILABLE), None))
        self.assertEqual([o.status for o in await self.orders()], [OrderStatus.CANCELLED.value])
        retried = await self.claim(grant_id, pg=panel())
        self.assertEqual(retried.status, OrderStatus.DELIVERED.value)

    async def test_an_unsent_request_keeps_the_gift_with_a_safe_message(self) -> None:
        grant_id = await self.add_gift()
        with self.assertRaises(ValueError) as caught:
            await self.claim(grant_id, pg=panel(side_effect=httpx.ConnectError("secret-host:8000 refused")))
        self.assertEqual(str(caught.exception), RETRY_MESSAGE)
        self.assertNotIn("secret-host", str(caught.exception))
        self.assertEqual((await self.grant(grant_id)).status, str(GrantStatus.AVAILABLE))

    async def test_an_unknown_panel_outcome_sends_the_gift_to_review_and_lists_the_order(self) -> None:
        grant_id = await self.add_gift()
        with self.assertRaises(GiftInReview):
            await self.claim(grant_id, pg=panel(side_effect=httpx.ReadTimeout("no answer")))
        gift = await self.grant(grant_id)
        self.assertEqual(gift.status, str(GrantStatus.REVIEW))
        [order] = await self.orders()
        self.assertEqual((order.status, gift.order_id), (OrderStatus.PAID.value, order.id))
        async with self.Session() as session:
            failures = await session.scalar(select(func.count()).select_from(DeliveryFailure)
                                            .where(DeliveryFailure.order_id == order.id))
        self.assertEqual(failures, 1)
        pg = panel()
        with self.assertRaises(ValueError):
            await self.claim(grant_id, pg=pg)
        pg.create_user_from_template.assert_not_awaited()

    async def test_the_retry_job_never_recreates_or_refunds_a_gift_order_in_doubt(self) -> None:
        grant_id = await self.add_gift()
        with self.assertRaises(GiftInReview):
            await self.claim(grant_id, pg=panel(side_effect=httpx.ReadTimeout("no answer")))
        later = datetime.now(timezone.utc) + timedelta(days=2)
        pg = panel()
        async with self.Session() as session:
            due = await due_failure_ids(session, now=later)
            with patch(PG, return_value=pg):
                for failure_id in due:
                    await recover_one(session, failure_id, now=later, panel_up=True)
        pg.create_user_from_template.assert_not_awaited()
        self.assertEqual([o.status for o in await self.orders()], [OrderStatus.PAID.value])
        async with self.Session() as session:
            self.assertEqual(await sync_service_gifts(session), 0)
        self.assertEqual((await self.grant(grant_id)).status, str(GrantStatus.REVIEW))

    async def test_another_customer_or_shop_cannot_claim_the_gift(self) -> None:
        grant_id = await self.add_gift()
        for user_id, shop_id in ((STRANGER, None), (CUSTOMER, SHOP)):
            with self.subTest(user=user_id, shop=shop_id), self.assertRaises(ValueError):
                await self.claim(grant_id, pg=panel(), user_id=user_id, shop_id=shop_id)
        self.assertEqual(await self.orders(), [])
        self.assertEqual((await self.grant(grant_id)).status, str(GrantStatus.AVAILABLE))

    async def test_a_plan_disabled_after_issue_is_not_delivered(self) -> None:
        grant_id = await self.add_gift()
        async with self.Session() as session:
            (await session.get(Plan, PLATFORM_PLAN)).is_active = False
            await session.commit()
        pg = panel()
        with self.assertRaises(ValueError):
            await self.claim(grant_id, pg=pg)
        pg.create_user_from_template.assert_not_awaited()
        self.assertEqual(await self.orders(), [])
        self.assertEqual((await self.grant(grant_id)).status, str(GrantStatus.AVAILABLE))

    async def test_an_expired_gift_is_not_delivered(self) -> None:
        grant_id = await self.add_gift(expires_in=timedelta(seconds=-1))
        with self.assertRaises(ValueError):
            await self.claim(grant_id, pg=panel())
        self.assertEqual(await self.orders(), [])

    async def test_a_service_gift_cannot_be_applied_to_a_service_or_settled_by_hand(self) -> None:
        grant_id = await self.add_gift()
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await apply_grant(session, user_id=CUSTOMER, shop_id=None, grant_id=grant_id, service_id=1)
        with self.assertRaises(GiftInReview):
            await self.claim(grant_id, pg=panel(side_effect=httpx.ReadTimeout("no answer")))
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await resolve_grant(session, None, grant_id, outcome=OUTCOME_APPLIED,
                                    actor=SimpleNamespace(id=1, username="admin"))
        self.assertEqual((await self.grant(grant_id)).status, str(GrantStatus.REVIEW))


class SyncTests(ServiceGiftCase):
    async def review_gift(self, key: str) -> tuple[int, int]:
        grant_id = await self.add_gift(key=key)
        with self.assertRaises(GiftInReview):
            await self.claim(grant_id, pg=panel(side_effect=httpx.ReadTimeout("no answer")))
        return grant_id, int((await self.grant(grant_id)).order_id)

    async def set_order(self, order_id: int, status: str, service_id: int | None = None) -> None:
        async with self.Session() as session:
            order = await session.get(Order, order_id)
            order.status, order.service_id = status, service_id
            await session.commit()

    async def test_sync_follows_the_order_staff_settled(self) -> None:
        delivered_gift, delivered_order = await self.review_gift("a")
        cancelled_gift, cancelled_order = await self.review_gift("b")
        await self.set_order(delivered_order, OrderStatus.DELIVERED.value)
        await self.set_order(cancelled_order, OrderStatus.CANCELLED.value)
        async with self.Session() as session:
            self.assertEqual(await sync_service_gifts(session), 2)
            self.assertEqual(await sync_service_gifts(session), 0, "safe to run twice")
        self.assertEqual((await self.grant(delivered_gift)).status, str(GrantStatus.APPLIED))
        returned = await self.grant(cancelled_gift)
        self.assertEqual((returned.status, returned.order_id), (str(GrantStatus.AVAILABLE), None))
        self.assertGreater(returned.expires_at, datetime.now(timezone.utc) + timedelta(days=2))

    async def test_sync_leaves_an_open_order_in_review(self) -> None:
        grant_id, _order_id = await self.review_gift("c")
        async with self.Session() as session:
            self.assertEqual(await sync_service_gifts(session), 0)
        self.assertEqual((await self.grant(grant_id)).status, str(GrantStatus.REVIEW))


class PlanRuleTests(ServiceGiftCase):
    async def test_only_the_shops_own_active_paid_plans_can_be_given(self) -> None:
        async with self.Session() as session:
            self.assertEqual((await gift_plan(session, None, PLATFORM_PLAN)).plan_id, PLATFORM_PLAN)
            self.assertEqual((await gift_plan(session, SHOP, SHOP_PLAN)).plan_id, SHOP_PLAN)
            for shop_id, plan_id in ((None, TRIAL_PLAN), (None, INACTIVE_PLAN), (None, SHOP_PLAN),
                                     (SHOP, OTHER_SHOP_PLAN), (SHOP, PLATFORM_PLAN), (None, True), (None, "1"),
                                     (None, 0), (None, -1), (None, 2**31)):
                with self.subTest(shop=shop_id, plan=plan_id), self.assertRaises(ValueError):
                    await gift_plan(session, shop_id, plan_id)
            self.assertEqual([p.plan_id for p in await gift_plan_choices(session, SHOP)], [SHOP_PLAN])

    async def test_gift_terms_skip_a_plan_that_can_no_longer_be_given(self) -> None:
        async with self.Session() as session:
            terms = await gift_terms(session, SHOP, KIND_SERVICE, SHOP_PLAN)
            self.assertEqual((terms.kind, terms.amount, terms.plan_id, terms.plan_name),
                             (KIND_SERVICE, 1, SHOP_PLAN, "نقره‌ای"))
            self.assertIsNone(await gift_terms(session, SHOP, KIND_SERVICE, OTHER_SHOP_PLAN))

    async def test_cashback_rule_refuses_another_shops_plan(self) -> None:
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await save_rule(session, OTHER_SHOP, SimpleNamespace(mode=MODE_SERVICE, gift_amount=SHOP_PLAN))

    async def test_staff_prize_value_takes_the_chosen_plan_of_this_shop_only(self) -> None:
        async with self.Session() as session:
            self.assertEqual(await staff_prize_value(session, shop_id=SHOP, prize_type=PRIZE_SERVICE, value=0,
                                                     plan_field=str(SHOP_PLAN)), SHOP_PLAN)
            self.assertEqual(await staff_prize_value(session, shop_id=SHOP, prize_type="traffic_gb", value=5,
                                                     plan_field=str(SHOP_PLAN)), 5)
            for plan_field in (str(OTHER_SHOP_PLAN), "", "-4", "4' OR 1=1"):
                with self.subTest(plan=plan_field), self.assertRaises(ValueError):
                    await staff_prize_value(session, shop_id=SHOP, prize_type=PRIZE_SERVICE, value=0,
                                            plan_field=plan_field)

    def test_cashback_form_reads_the_plan_for_a_service_rule(self) -> None:
        form = {"name": "هدیه", "mode": MODE_SERVICE, "event_new": "1", "allow_with_discount": "1"}
        self.assertEqual(rule_from_form({**form, "gift_plan_id": str(SHOP_PLAN), "gift_amount": "99"}).gift_amount,
                         SHOP_PLAN)
        for plan in ("", "0", "abc"):
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                rule_from_form({**form, "gift_plan_id": plan})

    def test_invite_gift_form_reads_the_plan_for_a_service_side(self) -> None:
        side = gift_side(KIND_SERVICE, "", label="دعوت‌کننده", plan=str(SHOP_PLAN))
        self.assertEqual((side.kind, side.amount), (KIND_SERVICE, SHOP_PLAN))
        with self.assertRaises(ValueError):
            gift_side(KIND_SERVICE, "", label="دعوت‌کننده", plan="abc")


class PrizeServiceGiftTests(ServiceGiftCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            (await session.get(BotUser, CUSTOMER)).reseller_id = SHOP
            for key, value in (("loyalty_enabled", "1"), ("lucky_wheel_enabled", "1"),
                               ("lucky_wheel_spin_cost_points", "0"), ("lucky_wheel_daily_limit", "10"),
                               ("lucky_wheel_cooldown_seconds", "0"), ("lucky_wheel_free_spins_daily", "0")):
                await set_setting(session, key, value, reseller_id=SHOP)
            await session.commit()
        self.token = set_shop_reseller_id(SHOP)

    async def asyncTearDown(self) -> None:
        reset_shop_reseller_id(self.token)
        await super().asyncTearDown()

    async def customer(self, session) -> BotUser:
        return await session.get(BotUser, CUSTOMER, populate_existing=True)

    async def test_wheel_service_prize_issues_a_service_gift_in_the_wheels_shop(self) -> None:
        async with self.Session() as session:
            await upsert_prize(session, reseller_id=SHOP, label="سرویس", prize_type=PRIZE_SERVICE,
                               prize_value=SHOP_PLAN, weight=1)
        async with self.Session() as session:
            result = await spin(session, await self.customer(session), idempotency_key="w-1", random_fn=lambda n: 0)
        gift = await self.grant(result.gift_id)
        self.assertEqual((gift.kind, gift.amount, gift.plan_id, gift.plan_name, gift.shop_id, gift.status),
                         (KIND_SERVICE, 1, SHOP_PLAN, "نقره‌ای", SHOP, str(GrantStatus.AVAILABLE)))

    async def test_a_spin_never_lands_on_a_service_prize_whose_plan_was_disabled(self) -> None:
        async with self.Session() as session:
            await upsert_prize(session, reseller_id=SHOP, label="سرویس", prize_type=PRIZE_SERVICE,
                               prize_value=SHOP_PLAN, weight=1)
            await upsert_prize(session, reseller_id=SHOP, label="حجم", prize_type="traffic_gb", prize_value=2, weight=1)
            (await session.get(Plan, SHOP_PLAN)).is_active = False
            await session.commit()
        async with self.Session() as session:
            result = await spin(session, await self.customer(session), idempotency_key="w-2", random_fn=lambda n: 0)
        self.assertEqual(result.prize_type, "traffic_gb")

    async def test_wheel_refuses_another_shops_plan_as_a_prize(self) -> None:
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await upsert_prize(session, reseller_id=SHOP, label="سرویس", prize_type=PRIZE_SERVICE,
                                   prize_value=OTHER_SHOP_PLAN, weight=1)

    async def test_club_service_reward_saves_a_gift_without_choosing_a_service(self) -> None:
        async with self.Session() as session:
            session.add(LoyaltyReward(id=1, name="سرویس", reward_type=PRIZE_SERVICE, reward_value=SHOP_PLAN,
                                      points_cost=200, enabled=True, reseller_id=SHOP))
            session.add(ShopPoints(user_id=CUSTOMER, reseller_id=SHOP, balance=500))
            await session.commit()
        async with self.Session() as session:
            redemption = await redeem_reward(session, await self.customer(session), 1, idempotency_key="r-1",
                                             service_id=None)
        self.assertIn(PrizeOutcome.SAVED.value, redemption.meta_json or "")
        async with self.Session() as session:
            [gift] = list(await session.scalars(select(RewardGrant)))
        self.assertEqual((gift.kind, gift.plan_id, gift.shop_id), (KIND_SERVICE, SHOP_PLAN, SHOP))

    async def test_club_reward_with_a_disabled_plan_is_refused_without_spending_points(self) -> None:
        async with self.Session() as session:
            session.add(LoyaltyReward(id=2, name="سرویس", reward_type=PRIZE_SERVICE, reward_value=SHOP_PLAN,
                                      points_cost=200, enabled=True, reseller_id=SHOP))
            session.add(ShopPoints(user_id=CUSTOMER, reseller_id=SHOP, balance=500))
            await session.commit()
            (await session.get(Plan, SHOP_PLAN)).is_active = False
            await session.commit()
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await redeem_reward(session, await self.customer(session), 2, idempotency_key="r-2", service_id=None)
        async with self.Session() as session:
            points = await session.scalar(select(ShopPoints.balance).where(ShopPoints.user_id == CUSTOMER))
            gifts = await session.scalar(select(func.count()).select_from(RewardGrant))
        self.assertEqual((points, gifts), (500, 0))

    async def test_issue_refuses_a_plan_disabled_since_setup(self) -> None:
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await issue_prize_gift(session, shop_id=SHOP, user_id=CUSTOMER, source="wheel", key="k",
                                       prize_type=PRIZE_SERVICE, amount=INACTIVE_PLAN)


class MiniAppClaimTests(ServiceGiftCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.customer_id = CUSTOMER

        async def load_user(session, request: Request) -> BotUser:
            request.state.mini_scope = MiniScope(shop_id=None)
            return await session.get(BotUser, self.customer_id)

        for target, mock in (("app.api.miniapp_gifts.load_mini_user", AsyncMock(side_effect=load_user)),
                             ("app.api.miniapp_gifts.notify_purchase_outside_bot", AsyncMock()), (PG, None)):
            patcher = patch(target, mock) if mock is not None else patch(target, return_value=self.pg_for_test())
            patcher.start()
            self.addCleanup(patcher.stop)
        app = FastAPI()

        async def get_db():  # noqa: ANN202 - FastAPI dependency generator
            async with self.Session() as session:
                yield session

        register_miniapp_gifts(app, get_db=get_db)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mini")
        self.addAsyncCleanup(self.client.aclose)

    def pg_for_test(self) -> SimpleNamespace:
        self.pg = panel()
        return self.pg

    async def test_claim_creates_the_service_once_and_lists_the_gift_as_a_service(self) -> None:
        grant_id = await self.add_gift()
        listed = (await self.client.get("/api/mini/gifts")).json()["gifts"]
        self.assertEqual([(g["id"], g["is_service"]) for g in listed], [(grant_id, True)])
        first = await self.client.post(f"/api/mini/gifts/{grant_id}/claim")
        again = await self.client.post(f"/api/mini/gifts/{grant_id}/claim")
        self.assertEqual(first.status_code, 200)
        self.assertFalse(first.json()["review"])
        self.assertEqual(again.json()["service_id"], first.json()["service_id"])
        self.pg.create_user_from_template.assert_awaited_once()

    async def test_another_customers_gift_and_malformed_ids_are_refused(self) -> None:
        grant_id = await self.add_gift(user_id=STRANGER)
        self.assertEqual((await self.client.post(f"/api/mini/gifts/{grant_id}/claim")).status_code, 400)
        self.assertEqual((await self.client.post("/api/mini/gifts/0/claim")).status_code, 400)
        self.assertEqual((await self.client.post("/api/mini/gifts/abc/claim")).status_code, 422)
        self.pg.create_user_from_template.assert_not_awaited()
        self.assertEqual(await self.orders(), [])


class MigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade_keep_rows(self) -> None:
        path = ROOT / "alembic/versions/0170_service_gifts.py"
        spec = importlib.util.spec_from_file_location("service_gifts_migration", path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE reward_grants (id INTEGER PRIMARY KEY)"))
            conn.execute(sa.text("INSERT INTO reward_grants (id) VALUES (1)"))
            for step in (module.upgrade, module.upgrade):
                with Operations.context(MigrationContext.configure(conn)):
                    step()
            columns = {c["name"] for c in sa.inspect(conn).get_columns("reward_grants")}
            self.assertTrue({"plan_id", "plan_name", "order_id"} <= columns)
            self.assertIn("uq_reward_grants_order", {i["name"] for i in sa.inspect(conn).get_indexes("reward_grants")})
            with Operations.context(MigrationContext.configure(conn)):
                module.downgrade()
            columns = {c["name"] for c in sa.inspect(conn).get_columns("reward_grants")}
            self.assertFalse({"plan_id", "plan_name", "order_id"} & columns)
            self.assertEqual(conn.execute(sa.text("SELECT count(*) FROM reward_grants")).scalar(), 1)


if __name__ == "__main__":
    unittest.main()
