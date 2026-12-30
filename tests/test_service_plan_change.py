"""A customer moves a service to a dearer plan inside its period: price, delivery once, refund, access."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import FastAPI
from sqlalchemy import func, select, update

from app.api.miniapp_plan_change import register_miniapp_plan_change
from app.bot.handlers import service_plan_change as bot_screen
from app.db.models import BotUser, Order, Plan, PlanCategory, ResellerSetting, ServiceAutomation, Setting, UserService
from app.services.auto_renew_offer import is_manual_renewal
from app.services.cancellation_refund import period_order_ids, period_payment
from app.services.cashback import quote_cashback
from app.services.orders import (
    FRESH_NEEDS_WALLET,
    apply_renewal,
    pay_with_wallet,
    renew_service_with_plan,
    start_card_payment,
)
from app.services.payg_pricing import ChargeEvent
from app.services.plan_change_notes import WAY_DIFFERENCE, WAY_FRESH, change_way
from app.services.plan_change_settings import ENABLED_KEY
from app.services.retention_report import retention_report
from app.services.service_plan_change import (
    CHANGE_OFF,
    INVALID_KEY,
    NOT_CHANGEABLE,
    NOT_THIS_PERIOD,
    NOTHING_DEARER,
    PERIOD_CHANGED,
    PERIOD_ENDING,
    PRICE_CHANGED,
    auto_renew_note,
    change_view,
    create_change_order,
    may_change_plan,
)
from app.services.service_renewals import PANEL_DOWN, RenewalPendingReview
from app.services.switched_off import SERVICE_OFF
from app.services.users import clear_settings_cache, get_all_settings
from tests.test_renewal_preview import DAY, GB, RenewalFixture

BIG, UNLIMITED, LONG, CHEAP, FEWER_DEVICES, SAME_SIZE = 2, 3, 4, 5, 6, 7
KEY = "a" * 32
OTHER_KEY = "b" * 32


class PlanChangeCase(RenewalFixture):
    """A 30-day, 10 GB service bought ten days ago for 200, with 3 GB used and 20 days left."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        self.session.add_all([
            Setting(key=ENABLED_KEY, value="1"),
            Plan(id=BIG, name="پلن بزرگ", price=500, data_limit_gb=50, duration_days=30),
            Plan(id=UNLIMITED, name="نامحدود", price=800, data_limit_gb=None, duration_days=30),
            Plan(id=LONG, name="سه‌ماهه", price=600, data_limit_gb=40, duration_days=90),
            Plan(id=CHEAP, name="ارزان", price=150, data_limit_gb=80, duration_days=30),
            Plan(id=FEWER_DEVICES, name="کم‌دستگاه", price=900, data_limit_gb=90, duration_days=30, hwid_policy="limit",
                 hwid_limit=1),
            Plan(id=SAME_SIZE, name="هم‌اندازه", price=700, data_limit_gb=10, duration_days=30),
        ])
        self.bought = await self.add_purchase(200, days_ago=10)
        self.pg.info.update(expire=int(time.time()) + 20 * DAY + 3600, hwid_limit=3)

    async def add_purchase(self, amount: int, *, days_ago: float, **values) -> Order:
        order = Order(
            user_id=1, plan_id=values.pop("plan_id", 1), amount=amount, status="delivered", service_id=1,
            delivered_at=datetime.now(timezone.utc) - timedelta(days=days_ago), **values,
        )
        self.session.add(order)
        await self.session.commit()
        return order

    async def offers(self) -> dict[int, dict[str, int]]:
        view = await change_view(self.session, user_id=1, service=self.service, shop_id=None)
        return {int(row.plan.id): {offer.way: offer.amount for offer in row.offers} for row in view.plans}

    async def order(self, plan_id: int, way: str, amount: int, *, key: str = KEY, user_id: int = 1) -> Order:
        return await create_change_order(
            self.session, user_id=user_id, service=self.service, plan=await self.session.get(Plan, plan_id), way=way,
            shop_id=None, agreed_amount=amount, request_key=key,
        )

    async def wallet(self) -> int:
        await self.session.refresh(self.user)
        return int(self.user.wallet_balance)

    async def refused(self, message: str, awaitable) -> None:
        with self.assertRaises(ValueError) as caught:
            await awaitable
        self.assertEqual(str(caught.exception), message)

    async def order_count(self) -> int:
        return int(await self.session.scalar(select(func.count(Order.id))) or 0)


class OfferTests(PlanChangeCase):
    async def test_each_plan_shows_the_difference_and_a_new_period_less_the_unused_rest(self) -> None:
        # 20 whole days of 31 begun ones are left, and 70% of the volume: the smaller share is 20/31.
        credit = 200 * 20 // 31
        self.assertEqual(await self.offers(), {
            BIG: {WAY_DIFFERENCE: 300, WAY_FRESH: 500 - credit},
            UNLIMITED: {WAY_DIFFERENCE: 600, WAY_FRESH: 800 - credit},
            # Another length has no «same end date» way; nor has a plan with fewer devices or nothing more.
            LONG: {WAY_FRESH: 600 - credit},
            FEWER_DEVICES: {WAY_FRESH: 900 - credit},
            SAME_SIZE: {WAY_FRESH: 700 - credit},
        })

    async def test_an_empty_list_says_whether_a_dearer_plan_exists(self) -> None:
        async def reason() -> str:
            return (await change_view(self.session, user_id=1, service=self.service, shop_id=None)).nothing

        self.assertEqual(await reason(), "")
        # A dearer plan of another length needs a new period, and nothing is left of this one to give for it.
        await self.session.execute(update(Plan).where(Plan.id.not_in([1, LONG])).values(is_active=False))
        self.pg.info["used_traffic"] = 10 * GB
        await self.session.commit()
        self.assertEqual(await reason(), NOT_THIS_PERIOD)
        await self.session.execute(update(Plan).where(Plan.id == LONG).values(price=100))
        await self.session.commit()
        self.session.expire_all()
        await self.session.refresh(self.service)
        self.assertEqual(await reason(), NOTHING_DEARER)

    async def test_the_credit_follows_the_volume_when_less_of_it_is_left(self) -> None:
        self.pg.info["used_traffic"] = 9 * GB
        self.assertEqual((await self.offers())[BIG][WAY_FRESH], 500 - 20)

    async def test_a_price_raised_after_the_purchase_was_never_paid(self) -> None:
        self.plan.price = 400
        await self.session.commit()
        self.assertEqual((await self.offers())[BIG][WAY_DIFFERENCE], 300)

    async def test_a_discounted_purchase_is_worth_its_price_but_credits_only_what_was_paid(self) -> None:
        self.bought.amount, self.bought.discount_amount = 50, 150
        await self.session.commit()
        self.assertEqual((await self.offers())[BIG], {WAY_DIFFERENCE: 300, WAY_FRESH: 500 - 50 * 20 // 31})

    async def test_a_free_service_pays_the_whole_price_and_has_no_credit(self) -> None:
        self.bought.amount = 0
        await self.session.commit()
        self.assertEqual((await self.offers())[BIG], {WAY_DIFFERENCE: 500})

    async def test_a_longer_rest_of_an_unlimited_plan_costs_every_day_of_it(self) -> None:
        self.pg.info["expire"] = int(time.time()) + 45 * DAY - 60
        offers = await self.offers()
        self.assertEqual(offers[UNLIMITED][WAY_DIFFERENCE], 900)
        self.assertEqual(offers[BIG][WAY_DIFFERENCE], 300, "a volume is sold once, whatever the days")

    async def test_an_unlimited_service_has_no_way_to_a_limited_volume_inside_the_period(self) -> None:
        self.plan.data_limit_gb = None
        self.pg.info["data_limit"] = 0
        await self.session.commit()
        self.assertNotIn(WAY_DIFFERENCE, (await self.offers())[BIG])

    async def test_a_service_that_never_ends_gives_no_credit(self) -> None:
        self.pg.info.update(data_limit=0, expire=0)
        self.assertTrue(all(WAY_FRESH not in ways for ways in (await self.offers()).values()))

    async def test_another_category_is_a_new_period_only_and_needs_the_shops_switch(self) -> None:
        self.session.add_all([PlanCategory(id=10, name="حجمی"), PlanCategory(id=11, name="ویژه")])
        await self.session.flush()
        self.plan.category_id = 10
        other = await self.session.get(Plan, BIG)
        other.category_id, other.pg_group_ids = 11, "5"
        await self.session.commit()
        self.assertEqual(await self.offers(), {})
        self.session.add(Setting(key="renewal_other_category", value="1"))
        await self.session.commit()
        clear_settings_cache()
        offers = await self.offers()
        self.assertEqual(list(offers[BIG]), [WAY_FRESH])
        await pay_with_wallet(self.session, await self.order(BIG, WAY_FRESH, offers[BIG][WAY_FRESH]), self.user)
        self.assertEqual(self.pg.writes[-1]["group_ids"], [5])


class RefusalTests(PlanChangeCase):
    async def view(self):
        return await change_view(self.session, user_id=1, service=self.service, shop_id=None)

    async def test_the_switch_is_off_until_the_shop_turns_it_on(self) -> None:
        (await self.session.scalar(select(Setting).where(Setting.key == ENABLED_KEY))).value = "0"
        await self.session.commit()
        clear_settings_cache()
        await self.refused(CHANGE_OFF, self.view())
        await self.refused(CHANGE_OFF, self.order(BIG, WAY_DIFFERENCE, 300))
        self.assertFalse(await may_change_plan(self.session, self.service, await get_all_settings(self.session)))

    async def test_services_without_a_known_purchase_are_refused(self) -> None:
        self.service.plan_id = BIG
        await self.session.commit()
        await self.refused(NOT_CHANGEABLE, self.view())
        self.assertFalse(await may_change_plan(self.session, self.service, {ENABLED_KEY: "1"}))

    async def test_a_trial_is_refused(self) -> None:
        self.plan.is_trial = True
        await self.session.commit()
        await self.refused(NOT_CHANGEABLE, self.view())

    async def test_an_ending_period_and_a_service_staff_turned_off_are_refused(self) -> None:
        self.pg.info["expire"] = int(time.time()) + DAY - 60
        await self.refused(PERIOD_ENDING, self.view())
        self.pg.info.update(status="disabled", expire=int(time.time()) + 9 * DAY)
        await self.refused(SERVICE_OFF, self.view())

    async def test_a_silent_panel_sells_nothing(self) -> None:
        self.pg.get_user_by_id = AsyncMock(side_effect=httpx.ConnectError("down"))
        await self.refused(PANEL_DOWN, self.order(BIG, WAY_DIFFERENCE, 300))
        self.assertEqual(await self.order_count(), 1)

    async def test_another_customer_and_another_shops_plan_are_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "متعلق"):
            await self.order(BIG, WAY_DIFFERENCE, 300, user_id=2)
        (await self.session.get(Plan, BIG)).owner_reseller_id = 2
        await self.session.commit()
        with self.assertRaisesRegex(ValueError, "فروشگاه"):
            await self.order(BIG, WAY_DIFFERENCE, 300)
        self.assertEqual(await self.order_count(), 1)

    async def test_a_shops_switch_and_services_stay_its_own(self) -> None:
        other_shop = 2
        await self.refused(CHANGE_OFF, change_view(self.session, user_id=1, service=self.service, shop_id=other_shop))
        self.session.add(ResellerSetting(reseller_user_id=other_shop, key=ENABLED_KEY, value="1"))
        await self.session.commit()
        clear_settings_cache()
        with self.assertRaises(ValueError) as caught:
            await change_view(self.session, user_id=1, service=self.service, shop_id=other_shop)
        self.assertNotEqual(str(caught.exception), CHANGE_OFF)
        with self.assertRaises(ValueError):
            await create_change_order(
                self.session, user_id=1, service=self.service, plan=await self.session.get(Plan, BIG),
                way=WAY_DIFFERENCE, shop_id=other_shop, agreed_amount=300, request_key=KEY,
            )
        self.assertEqual(await self.order_count(), 1)

    async def test_an_unshown_price_a_wrong_way_and_a_used_key_are_refused(self) -> None:
        for amount in (0, 1, 299, True, "300", None):
            with self.subTest(amount=amount):
                await self.refused(PRICE_CHANGED, self.order(BIG, WAY_DIFFERENCE, amount))
        await self.refused(INVALID_KEY, self.order(BIG, "auto", 300))
        await self.refused(INVALID_KEY, self.order(BIG, WAY_DIFFERENCE, 300, key=None))
        await self.refused(NOT_CHANGEABLE, self.order(CHEAP, WAY_DIFFERENCE, 0))
        await self.order(BIG, WAY_DIFFERENCE, 300)
        await self.refused(INVALID_KEY, self.order(UNLIMITED, WAY_DIFFERENCE, 600))
        await self.refused(INVALID_KEY, self.order(BIG, WAY_FRESH, 371))


class DeliveryTests(PlanChangeCase):
    async def change(self, plan_id: int, way: str) -> Order:
        amount = (await self.offers())[plan_id][way]
        return await pay_with_wallet(self.session, await self.order(plan_id, way, amount), self.user)

    async def test_the_difference_adds_volume_and_keeps_the_end_date_and_the_usage(self) -> None:
        expire = self.pg.info["expire"]
        order = await self.change(BIG, WAY_DIFFERENCE)
        await pay_with_wallet(self.session, order, self.user)
        self.assertEqual((order.status, await self.wallet()), ("delivered", 700))
        self.assertEqual(self.pg.writes, [{"status": "active", "data_limit": 50 * GB, "expire": expire}])
        self.pg.reset_user_by_id.assert_not_awaited()
        self.assertEqual(self.service.plan_id, BIG)

    async def test_bought_volume_stays_beside_the_new_plans(self) -> None:
        self.pg.info["data_limit"] = 15 * GB
        await self.change(BIG, WAY_DIFFERENCE)
        self.assertEqual(self.pg.info["data_limit"], 55 * GB)

    async def test_the_start_of_the_period_stays_until_the_volume_is_unlimited(self) -> None:
        self.service.period_used_baseline_bytes = GB
        await self.session.commit()
        await self.change(BIG, WAY_DIFFERENCE)
        self.assertEqual(self.service.period_used_baseline_bytes, GB)
        amount = (await self.offers())[UNLIMITED][WAY_DIFFERENCE]
        await pay_with_wallet(self.session, await self.order(UNLIMITED, WAY_DIFFERENCE, amount, key=OTHER_KEY), self.user)
        self.assertEqual((self.pg.info["data_limit"], self.service.period_used_baseline_bytes), (0, None))
        self.assertEqual(amount, 300, "the second change pays only above the first")

    async def test_a_service_that_has_not_started_keeps_waiting(self) -> None:
        self.pg.info.update(status="on_hold", expire=0, on_hold_expire_duration=30 * DAY)
        await self.change(BIG, WAY_DIFFERENCE)
        self.assertEqual(self.pg.writes[-1], {
            "status": "on_hold", "data_limit": 50 * GB, "expire": 0, "on_hold_expire_duration": 30 * DAY,
        })

    async def test_a_used_up_volume_works_again(self) -> None:
        self.pg.info.update(status="limited", used_traffic=10 * GB)
        await self.change(BIG, WAY_DIFFERENCE)
        self.assertEqual((self.pg.info["status"], self.pg.info["data_limit"]), ("active", 50 * GB))

    async def test_a_new_period_starts_from_now_and_carries_nothing(self) -> None:
        order = await self.change(BIG, WAY_FRESH)
        self.assertEqual(await self.wallet(), 1000 - order.amount)
        self.assertEqual(self.pg.info["data_limit"], 53 * GB, "50 GB above the 3 GB already used")
        self.assertAlmostEqual(self.pg.info["expire"], time.time() + 30 * DAY, delta=10)
        self.assertEqual(self.service.period_used_baseline_bytes, 3 * GB)

    async def test_a_lost_answer_keeps_the_payment_and_the_retry_repeats_the_same_target(self) -> None:
        order = await self.order(BIG, WAY_DIFFERENCE, 300)
        self.pg.fail_after_write = True
        with self.assertRaises(RenewalPendingReview):
            await pay_with_wallet(self.session, order, self.user)
        self.assertEqual(await self.wallet(), 700)
        self.pg.fail_after_write = False
        await pay_with_wallet(self.session, order, self.user)
        self.assertEqual(self.pg.writes[0], self.pg.writes[1])
        self.assertEqual((self.pg.info["data_limit"], order.status, await self.wallet()), (50 * GB, "delivered", 700))

    async def test_a_refusal_of_the_panel_gives_the_money_back(self) -> None:
        order = await self.order(BIG, WAY_DIFFERENCE, 300)
        self.pg.reject = True
        with self.assertRaises(Exception):  # noqa: B017 - the panel's own refusal
            await pay_with_wallet(self.session, order, self.user)
        self.assertEqual((await self.wallet(), self.service.plan_id), (1000, 1))

    async def test_a_repeated_request_finds_its_order(self) -> None:
        first = await self.order(BIG, WAY_DIFFERENCE, 300)
        await pay_with_wallet(self.session, first, self.user)
        again = await self.order(BIG, WAY_DIFFERENCE, 300)
        await pay_with_wallet(self.session, again, self.user)
        self.assertEqual((first.id, await self.wallet(), len(self.pg.writes)), (again.id, 700, 1))

    async def test_of_two_orders_for_one_period_only_the_first_is_applied(self) -> None:
        first = await self.order(BIG, WAY_DIFFERENCE, 300)
        second = await self.order(UNLIMITED, WAY_DIFFERENCE, 600, key=OTHER_KEY)
        await pay_with_wallet(self.session, first, self.user)
        await self.refused(PERIOD_CHANGED, pay_with_wallet(self.session, second, self.user))
        self.assertEqual((await self.wallet(), len(self.pg.writes)), (700, 1))

    async def test_an_approved_receipt_for_a_period_renewed_since_changes_nothing(self) -> None:
        order = await self.order(BIG, WAY_DIFFERENCE, 300)
        renewal = await renew_service_with_plan(self.session, user_id=1, service=self.service, plan=self.plan)
        await pay_with_wallet(self.session, renewal, self.user)
        order.status = "paid"
        await self.session.commit()
        await self.refused(
            PERIOD_CHANGED, apply_renewal(self.session, order, self.service, await self.session.get(Plan, BIG))
        )
        self.assertEqual((order.status, order.service_mutation_pending, len(self.pg.writes)), ("paid", False, 1))

    async def test_a_new_period_is_not_sold_for_a_credit_that_was_used_meanwhile(self) -> None:
        order = await self.order(BIG, WAY_FRESH, (await self.offers())[BIG][WAY_FRESH])
        self.pg.info["used_traffic"] = 9 * GB
        await self.refused(PRICE_CHANGED, pay_with_wallet(self.session, order, self.user))
        self.assertEqual(await self.wallet(), 1000)

    async def test_a_new_period_takes_no_receipt(self) -> None:
        order = await self.order(BIG, WAY_FRESH, (await self.offers())[BIG][WAY_FRESH])
        await self.refused(FRESH_NEEDS_WALLET, start_card_payment(self.session, order, 1))
        self.assertEqual(order.status, "pending")

    async def test_an_older_release_refuses_the_order_instead_of_renewing_for_the_difference(self) -> None:
        order = await self.order(BIG, WAY_DIFFERENCE, 300)
        self.assertNotEqual(json.loads(order.renewal_snapshot)["version"], 1)

    async def test_the_shop_pays_the_platform_only_for_the_added_volume(self) -> None:
        from app.services.orders import _sold_change

        difference = json.loads((await self.order(BIG, WAY_DIFFERENCE, 300)).renewal_snapshot)
        sold = _sold_change(difference)
        self.assertEqual((sold.event, sold.data_limit_bytes - sold.previous_limit_bytes), (ChargeEvent.ADD_VOLUME, 40 * GB))
        unlimited = _sold_change({**difference, "added_bytes": None})
        self.assertEqual((unlimited.data_limit_bytes, unlimited.previous_limit_bytes), (0, 10 * GB))


class PeriodMoneyTests(PlanChangeCase):
    async def change(self, plan_id: int, way: str, key: str = KEY) -> Order:
        amount = (await self.offers())[plan_id][way]
        return await pay_with_wallet(self.session, await self.order(plan_id, way, amount, key=key), self.user)

    async def test_a_refund_counts_the_purchase_and_the_difference(self) -> None:
        order = await self.change(BIG, WAY_DIFFERENCE)
        payment = await period_payment(self.session, self.service)
        self.assertEqual(payment.amount, 500)
        self.assertEqual(payment.started_at, self.bought.delivered_at)
        self.assertEqual(await period_order_ids(self.session, self.service), [order.id, self.bought.id])

    async def test_a_refund_of_a_new_period_counts_its_credit_once(self) -> None:
        older = await self.add_purchase(200, days_ago=40)
        # Orders are read newest first by id, so the older purchase is moved before the current one.
        self.bought.service_id, self.bought.status = None, "cancelled"
        await self.session.commit()
        await self.add_purchase(200, days_ago=10)
        order = await self.change(BIG, WAY_FRESH)
        credit = json.loads(order.renewal_snapshot)["credit"]
        self.assertEqual((await period_payment(self.session, self.service)).amount, order.amount + credit)
        self.assertEqual(order.amount + credit, 500)
        ids = await period_order_ids(self.session, self.service)
        self.assertNotIn(older.id, ids, "only the period whose money was taken over")
        self.assertEqual(len(ids), 2)

    async def test_a_plan_change_earns_no_cashback_and_is_no_manual_renewal(self) -> None:
        order = await self.change(BIG, WAY_DIFFERENCE)
        with patch("app.services.cashback.cashback_enabled", AsyncMock(return_value=True)):
            self.assertEqual(await quote_cashback(self.session, order, at=datetime.now(timezone.utc)), (None, 0))
        self.assertFalse(is_manual_renewal(order))

    async def test_a_plan_change_inside_the_period_is_no_renewal_in_the_report(self) -> None:
        await self.change(BIG, WAY_DIFFERENCE)
        report = await retention_report(self.session, shop_id=None)
        self.assertEqual((report["renewal_count"], report["renewal_amount"]), (0, 0))

    async def test_automatic_renewal_keeps_its_plan_and_the_customer_is_told(self) -> None:
        target = await self.session.get(Plan, BIG)
        self.assertIsNone(await auto_renew_note(self.session, self.service, target))
        self.session.add(ServiceAutomation(service_id=1, renew_enabled=True, renew_plan_id=1))
        await self.session.commit()
        self.assertIn("Monthly", await auto_renew_note(self.session, self.service, target))


class MiniAppTests(PlanChangeCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.ui = {"pay_wallet_enabled": "1"}
        app = FastAPI()

        async def get_db():
            yield self.session

        scope = type("Scope", (), {"shop_id": None})()
        for target, value in (
            ("app.api.miniapp_plan_change.load_mini_user", AsyncMock(side_effect=self.caller)),
            ("app.api.miniapp_pages.assert_mini_force_join", AsyncMock()),
            ("app.api.miniapp_pages.get_all_settings", AsyncMock(side_effect=lambda *_a, **_k: self.ui)),
            ("app.api.miniapp_plan_change.mini_scope", lambda request: scope),
            ("app.api.miniapp_pages.mini_scope", lambda request: scope),
            ("app.api.miniapp_plan_change.notify_purchase_outside_bot", AsyncMock()),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.user_id = 1
        register_miniapp_plan_change(app, get_db=get_db)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def caller(self, *_args) -> BotUser:
        return await self.session.get(BotUser, self.user_id)

    async def listed(self) -> dict:
        response = await self.client.get("/api/mini/service/1/plan-change")
        self.assertEqual(response.status_code, 200, response.text)
        return {row["id"]: row for row in response.json()["plans"]}

    async def test_the_shown_offer_is_bought_once(self) -> None:
        offer = (await self.listed())[BIG]["offers"][0]
        body = {"service_id": 1, "plan_id": BIG, "way": offer["way"], "amount": offer["amount"],
                "request_key": offer["request_key"]}
        for _ in range(2):
            response = await self.client.post("/api/mini/plan-change", json=body)
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((response.json()["wallet"], len(self.pg.writes)), (700, 1))

    async def test_a_tampered_price_and_a_poor_wallet_are_refused(self) -> None:
        body = {"service_id": 1, "plan_id": BIG, "way": WAY_DIFFERENCE, "amount": 1, "request_key": KEY}
        response = await self.client.post("/api/mini/plan-change", json=body)
        self.assertEqual((response.status_code, response.json()["detail"]), (400, PRICE_CHANGED))
        self.user.wallet_balance = 299
        await self.session.commit()
        response = await self.client.post("/api/mini/plan-change", json={**body, "amount": 300})
        self.assertEqual(response.status_code, 400)
        self.assertEqual((self.pg.writes, await self.wallet()), ([], 299))

    async def test_another_customers_service_is_not_found(self) -> None:
        self.user_id = 2
        self.assertEqual((await self.client.get("/api/mini/service/1/plan-change")).status_code, 404)
        body = {"service_id": 1, "plan_id": BIG, "way": WAY_DIFFERENCE, "amount": 300, "request_key": KEY}
        self.assertEqual((await self.client.post("/api/mini/plan-change", json=body)).status_code, 404)

    async def test_the_wallet_switch_of_the_shop_closes_the_purchase(self) -> None:
        self.ui = {"pay_wallet_enabled": "0"}
        body = {"service_id": 1, "plan_id": BIG, "way": WAY_DIFFERENCE, "amount": 300, "request_key": KEY}
        self.assertEqual((await self.client.post("/api/mini/plan-change", json=body)).status_code, 403)
        self.assertEqual(await self.order_count(), 1)


class BotTests(PlanChangeCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.data: dict = {}
        self.shown: list[tuple[str, list[str]]] = []
        self.pay_screen = AsyncMock()

        async def show(_message, text, *, reply_markup=None, **_kwargs) -> None:
            buttons = [button.callback_data for row in reply_markup.inline_keyboard for button in row]
            self.shown.append((text, buttons))

        for name, value in (("safe_edit_text", show), ("present_order_pay", self.pay_screen), ("keep_message", Mock())):
            patcher = patch(f"app.bot.handlers.service_plan_change.{name}", value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def tap(self, data: str, *, user: BotUser | None = None) -> str | None:
        """Tap a button; the alert it answered with, if any."""
        async def update(**values) -> None:
            self.data.update(values)

        callback = SimpleNamespace(data=data, message=SimpleNamespace(), answer=AsyncMock())
        state = SimpleNamespace(update_data=update, get_data=AsyncMock(return_value=self.data))
        matched = [h for h in bot_screen.router.callback_query.handlers if (await h.check(callback))[0]]
        self.assertEqual(len(matched), 1, data)
        await matched[0].call(callback, session=self.session, db_user=user or self.user, state=state)
        call = callback.answer.await_args
        return call.args[0] if call and call.args else None

    async def test_from_the_list_to_the_payment_of_the_difference(self) -> None:
        await self.tap("svc:pc:1")
        self.assertIn(f"svc:pcp:1:{BIG}", self.shown[-1][1])
        await self.tap(f"svc:pcp:1:{BIG}")
        self.assertEqual(self.shown[-1][1][:2], [f"svc:pcw:1:{BIG}:d", f"svc:pcw:1:{BIG}:f"])
        for _ in range(2):
            self.assertIsNone(await self.tap(f"svc:pcw:1:{BIG}:d"))
        self.assertEqual(self.pay_screen.await_count, 2)
        self.assertEqual(len({call.args[3] for call in self.pay_screen.await_args_list}), 1, "one order for two taps")
        self.assertEqual((await self.wallet(), self.pg.writes), (1000, []))

    async def test_a_new_period_is_confirmed_before_the_wallet_is_charged(self) -> None:
        await self.tap(f"svc:pcp:1:{BIG}")
        await self.tap(f"svc:pcw:1:{BIG}:f")
        self.assertEqual((await self.wallet(), self.shown[-1][1][0]), (1000, f"svc:pcok:1:{BIG}:f"))
        await self.tap(f"svc:pcok:1:{BIG}:f")
        await self.tap(f"svc:pcok:1:{BIG}:f")
        self.assertEqual((await self.wallet(), len(self.pg.writes)), (1000 - (500 - 200 * 20 // 31), 1))

    async def test_a_forged_button_and_another_customer_buy_nothing(self) -> None:
        self.assertEqual(await self.tap(f"svc:pcok:1:{BIG}:f"), PRICE_CHANGED)
        await self.tap(f"svc:pcp:1:{BIG}")
        self.assertEqual(await self.tap(f"svc:pcw:1:{UNLIMITED}:d"), PRICE_CHANGED)
        self.assertIsNotNone(await self.tap(f"svc:pcw:1:{BIG}:d", user=self.other))
        self.assertEqual(await self.order_count(), 1)

    async def test_hostile_plan_names_are_escaped(self) -> None:
        (await self.session.get(Plan, BIG)).name = "<b>x</b>&"
        await self.session.commit()
        await self.tap(f"svc:pcp:1:{BIG}")
        self.assertIn("&lt;b&gt;x&lt;/b&gt;&amp;", self.shown[-1][0])


class NoteTests(PlanChangeCase):
    async def test_only_plan_change_notes_have_a_way(self) -> None:
        self.assertEqual(change_way("renew:7:difference"), WAY_DIFFERENCE)
        for note in (None, "", "renew:7", "renew:7:auto", "svc_addon:7:fresh", "difference"):
            with self.subTest(note=note):
                self.assertIsNone(change_way(note))

    async def test_the_entry_shows_only_for_a_running_bought_service(self) -> None:
        ui = {ENABLED_KEY: "1"}
        self.assertTrue(await may_change_plan(self.session, self.service, ui))
        self.service.quota_expire_at = datetime.now(timezone.utc) - timedelta(days=1)
        self.assertFalse(await may_change_plan(self.session, self.service, ui))
        linked = UserService(id=9, bot_user_id=1, pg_user_id=11, pg_username="x", plan_id=1, remark="linked")
        self.assertFalse(await may_change_plan(self.session, linked, ui))
