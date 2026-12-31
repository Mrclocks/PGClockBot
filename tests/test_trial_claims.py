"""Who may take a free trial is decided when the order is made, and a trial that failed never leaves a second one."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from sqlalchemy import select

from app.api.miniapp_feeds import catalog_plans_payload
from app.db.models import BotUser, Order, OrderStatus, PurchaseContact, TrialClaim, UserService
from app.services.orders import (
    DeliveryAttempt,
    cancel_order,
    create_order,
    manual_fulfill_unpaid_order,
    settle_failed_free_delivery,
)
from app.services.stuck_order_resolution import cancel_and_refund
from app.services.trial_claims import trial_needs_contact
from app.services.trial_offer import customer_trial_plans
from app.services.trial_user_actions import reset_trials
from app.services.users import reset_shop_reseller_id, set_setting, set_shop_reseller_id
from tests.test_miniapp_shop_readonly import SHOP
from tests.test_miniapp_shop_purchase import SHOP_TRIAL, ShopPurchaseFixture
from tests.trial_users_support import OWNER, TrialUsersTestCase

UI = {"trial_enabled": "1"}



class ClaimRuleTests(TrialUsersTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            self.trial_plan = await session.merge(self.trial_plan)
            self.trial_plan.is_active = True
            self.buyer = await self._user(session, 501)
            await session.commit()

    async def _service(self, session, plan, *, ended: bool) -> UserService:
        now = datetime.now(timezone.utc)
        service = UserService(
            bot_user_id=self.buyer.id, plan_id=plan.id, pg_user_id=1, pg_username=f"s{plan.id}{ended}",
            quota_status="expired" if ended else "active", quota_synced_at=now,
            quota_expire_at=now + timedelta(days=-1 if ended else 1),
        )
        session.add(service)
        await session.flush()
        return service

    async def _claims(self, session) -> list[TrialClaim]:
        return list(await session.scalars(select(TrialClaim)))

    async def test_an_ended_trial_does_not_hide_the_next_one_after_a_reset(self) -> None:
        async with self.Session() as session:
            await self._service(session, self.trial_plan, ended=True)
            await session.commit()
            self.assertEqual([p.id for p in await customer_trial_plans(session, UI, self.buyer.id)], [self.trial_plan.id])
            self.assertIsNotNone((await create_order(session, user_id=self.buyer.id, plan_id=self.trial_plan.id)).id)

    async def test_a_service_owner_is_refused_when_the_order_is_made(self) -> None:
        async with self.Session() as session:
            await self._service(session, self.paid_plan, ended=False)
            await session.commit()
            with self.assertRaisesRegex(ValueError, "سرویسی ندارد"):
                await create_order(session, user_id=self.buyer.id, plan_id=self.trial_plan.id)
            self.assertEqual(await self._claims(session), [], "a refusal keeps the trial")
            await set_setting(session, "trial_for_service_owners", "1")
            await create_order(session, user_id=self.buyer.id, plan_id=self.trial_plan.id)

    async def test_a_reset_skips_a_customer_whose_second_trial_still_runs(self) -> None:
        async with self.Session() as session:
            for ended in (True, False):
                await self._take_trial(session, self.buyer, service=await self._service(session, self.trial_plan, ended=ended))
            session.add(TrialClaim(user_id=self.buyer.id, shop_key="platform"))
            await session.commit()
            result = await reset_trials(session, staff={"role": "admin"}, shop_id=None, user_ids=[self.buyer.id])
            self.assertEqual((result.reset, result.refused), (0, 1))
            page = await self._list(session, {"role": "admin"}, None)
        self.assertEqual([(row.trial_state, row.has_running_trial) for row in page.rows], [("ended", True)])

    async def test_cancelling_a_purchase_never_returns_a_used_trial(self) -> None:
        async with self.Session() as session:
            # The trial's own order was deleted by the cleanup, or the claim came from an old bot.
            session.add(TrialClaim(user_id=self.buyer.id, shop_key="platform", order_id=None))
            order = await self._buy(session, self.buyer, status=OrderStatus.PENDING.value)
            await session.commit()
            await cancel_order(session, order)
            self.assertEqual(len(await self._claims(session)), 1)

    async def test_a_failed_trial_cannot_be_delivered_beside_the_next_one(self) -> None:
        async with self.Session() as session:
            failed = await create_order(session, user_id=self.buyer.id, plan_id=self.trial_plan.id)
            failed.status = OrderStatus.PAID.value
            await session.commit()
            await settle_failed_free_delivery(session, failed, attempt=DeliveryAttempt(), error="refused")
            self.assertEqual(failed.status, OrderStatus.CANCELLED.value)
            await create_order(session, user_id=self.buyer.id, plan_id=self.trial_plan.id)
            # An order an earlier version left open is refused as well.
            failed.status = OrderStatus.PENDING.value
            await session.commit()
            with self.assertRaisesRegex(ValueError, "آزاد شده"):
                await manual_fulfill_unpaid_order(session, failed)

    async def test_the_verified_purchase_number_serves_where_no_contact_can_be_shared(self) -> None:
        async with self.Session() as session:
            await set_setting(session, "trial_require_contact", "1")
            with self.assertRaisesRegex(ValueError, "داخل ربات"):
                await create_order(session, user_id=self.buyer.id, plan_id=self.trial_plan.id)
            session.add(PurchaseContact(user_id=self.buyer.id, shop_key=0, telegram_id=501, phone_hash="h" * 64))
            await session.commit()
            await create_order(session, user_id=self.buyer.id, plan_id=self.trial_plan.id)
            claim = (await self._claims(session))[0]
            self.assertEqual((claim.phone_hash, claim.telegram_id), ("h" * 64, 501))

    async def test_staff_closing_an_undelivered_trial_gives_it_back(self) -> None:
        async with self.Session() as session:
            stuck = await create_order(session, user_id=self.buyer.id, plan_id=self.trial_plan.id)
            stuck.status = OrderStatus.PAID.value
            stuck.updated_at = datetime.now(timezone.utc) - timedelta(days=1)
            await session.commit()
            await cancel_and_refund(session, OWNER, stuck.id, actor="admin")
            self.assertEqual(await self._claims(session), [])
            await create_order(session, user_id=self.buyer.id, plan_id=self.trial_plan.id)

    def test_the_iran_only_rule_asks_for_a_number_by_itself(self) -> None:
        self.assertTrue(trial_needs_contact({"trial_require_iran_phone": "1"}))
        self.assertTrue(trial_needs_contact({"trial_require_contact": "1"}))
        self.assertFalse(trial_needs_contact({}))


class MiniAppTrialTests(ShopPurchaseFixture):
    async def _state(self) -> tuple[str, int]:
        async with self.Session() as session:
            order = await session.scalar(select(Order).order_by(Order.id.desc()))
            return order.status, len(list(await session.scalars(select(TrialClaim))))

    async def test_a_refused_delivery_returns_the_trial(self) -> None:
        self.delivered.side_effect = ValueError("پنل نپذیرفت")
        body = {"plan_id": SHOP_TRIAL, "price": 0}
        self.assertEqual((await self.post("/api/mini/buy", body)).status_code, 400)
        self.assertEqual(await self._state(), (OrderStatus.CANCELLED.value, 0))
        self.delivered.side_effect = lambda _session, order, *a, **k: order
        self.assertEqual((await self.post("/api/mini/buy", body)).status_code, 200)

    async def test_a_silent_panel_returns_the_trial(self) -> None:
        with patch("app.services.orders.assert_order_deliverable", side_effect=ValueError("پنل پاسخ نمی‌دهد")):
            self.assertEqual((await self.post("/api/mini/buy", {"plan_id": SHOP_TRIAL, "price": 0})).status_code, 400)
        self.assertEqual(await self._state(), (OrderStatus.CANCELLED.value, 0))

    async def test_a_refused_service_name_returns_the_trial(self) -> None:
        with patch("app.api.miniapp_buy_extras.name_order_at_checkout", side_effect=ValueError("نام آزاد نیست")):
            self.assertEqual((await self.post("/api/mini/buy", {"plan_id": SHOP_TRIAL, "price": 0})).status_code, 400)
        self.assertEqual(await self._state(), (OrderStatus.CANCELLED.value, 0))

    async def test_an_unknown_outcome_keeps_the_trial_spent(self) -> None:
        async def lost(_session, _order, *, attempt=None, **_kwargs):
            attempt.panel_may_hold_account = True
            raise RuntimeError("the answer was lost")

        self.delivered.side_effect = lost
        await self.post("/api/mini/buy", {"plan_id": SHOP_TRIAL, "price": 0})
        self.assertEqual(await self._state(), (OrderStatus.PAID.value, 1))

    async def test_the_catalog_hides_the_trial_from_who_may_not_take_it(self) -> None:
        token = set_shop_reseller_id(SHOP)
        try:
            async with self.Session() as session:
                session.add(BotUser(id=77, telegram_id=77, referral_code="n77", role="user", reseller_id=SHOP))
                session.add(UserService(bot_user_id=77, pg_user_id=5, pg_username="mine", shop_id=SHOP))
                await session.commit()
                await set_setting(session, "trial_for_service_owners", "0", reseller_id=SHOP)

                async def lists_trial(user_id: int) -> bool:
                    plans = (await catalog_plans_payload(session, shop_id=SHOP, customer_id=user_id))["plans"]
                    return any(plan["is_trial"] for plan in plans)

                self.assertFalse(await lists_trial(77))
                await set_setting(session, "trial_for_service_owners", "1", reseller_id=SHOP)
                self.assertTrue(await lists_trial(77))
                await set_setting(session, "trial_enabled", "0", reseller_id=SHOP)
                self.assertFalse(await lists_trial(77))
        finally:
            reset_shop_reseller_id(token)
