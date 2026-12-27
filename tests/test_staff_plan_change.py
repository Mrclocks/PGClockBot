"""Staff move a customer's service to another plan: price, payment, once per screen, rights and scope."""

from __future__ import annotations

import secrets
import time
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.db.models import CustomerNotice, Order, Payment, Setting, ShopStaffAction
from app.services.orders import pay_with_wallet
from app.services.package_changes import WAY_RENEW
from app.services.plan_change_notes import WAY_DIFFERENCE, WAY_FRESH
from app.services.plan_change_settings import ENABLED_KEY
from app.services.service_plan_change import PRICE_CHANGED
from app.services.staff_action_claims import UnknownOutcome
from app.services.staff_plan_change import (
    ALREADY_DONE,
    NO_INVOICE,
    NO_RIGHT,
    NO_WALLET_RIGHT,
    NOT_APPLIED,
    PAY_FREE,
    PAY_INVOICE,
    PAY_WALLET,
    WAY_CLOSED,
    PlanChoice,
    change_customer_plan,
    may_charge_wallet,
    staff_change_view,
)
from app.services.users import clear_settings_cache
from tests.test_service_plan_change import BIG, CHEAP, DAY, GB, PlanChangeCase

OWNER = {"role": "admin", "web_owner": True, "org_depth": 0, "org_principal_id": 1, "username": "owner"}
ALL = {"update": True, "reset_usage": True}
RIGHTS = "app.services.staff_plan_change.customer_service_actions"


class StaffChangeCase(PlanChangeCase):
    """The customers' own switch is off; staff may change plans all the same."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        (await self.session.scalar(select(Setting).where(Setting.key == ENABLED_KEY))).value = "0"
        await self.session.commit()
        clear_settings_cache()
        self.bought_id = int(self.bought.id)
        self.bot = AsyncMock()
        self.rights = dict(ALL)
        for one in (
            patch(RIGHTS, lambda _staff: self.rights),
            patch("app.services.staff_plan_change.actor_from_staff", lambda staff, shop_id: self.actor(shop_id)),
            patch("app.services.reseller_bots.open_notify_bot_for_user", AsyncMock(return_value=(self.bot, True))),
        ):
            one.start()
            self.addCleanup(one.stop)

    @staticmethod
    def actor(shop_id):
        from app.services.staff_audit import ACTOR_PLATFORM_OWNER, StaffActor

        return StaffActor(shop_id=shop_id, kind=ACTOR_PLATFORM_OWNER, user_id=None, label="owner")

    async def view(self):
        return await staff_change_view(self.session, OWNER, customer=self.user, service=self.service, shop_id=None)

    async def change(self, plan_id=BIG, way=WAY_DIFFERENCE, payment=PAY_WALLET, amount=300, *, key=None, staff=OWNER, shop_id=None):
        # Every request loads these anew; a refusal before may have rolled the session back.
        await self.session.refresh(self.user)
        await self.session.refresh(self.service)
        return await change_customer_plan(
            self.session, staff, customer=self.user, service=self.service, shop_id=shop_id,
            choice=PlanChoice(plan_id, way, payment, amount, key or secrets.token_hex(16)), reason="درخواست مشتری",
        )

    async def orders(self) -> list[Order]:
        rows = await self.session.scalars(select(Order).where(Order.id != self.bought_id).order_by(Order.id))
        return list(rows)

    async def plan_id(self) -> int:
        await self.session.refresh(self.service)
        return int(self.service.plan_id)


class ViewTests(StaffChangeCase):
    async def test_every_other_plan_has_its_ways_and_a_cheaper_one_is_a_renewal(self) -> None:
        view = await self.view()
        self.assertEqual((view.current.id, view.wallet), (1, 1000))
        self.assertIsNone(view.plan(1))
        big = {one.way: (one.amount, one.payments) for one in view.plan(BIG).ways}
        self.assertEqual(big[WAY_DIFFERENCE], (300, (PAY_INVOICE, PAY_WALLET, PAY_FREE)))
        self.assertEqual(big[WAY_RENEW], (500, (PAY_INVOICE, PAY_WALLET, PAY_FREE)))
        self.assertEqual(big[WAY_FRESH][1], (PAY_WALLET, PAY_FREE), "the price of a new period falls every day")
        self.assertEqual([(one.way, one.amount) for one in view.plan(CHEAP).ways], [(WAY_RENEW, 150)])

    async def test_an_ended_period_can_only_be_renewed(self) -> None:
        self.pg.info["expire"] = int(time.time()) - DAY
        self.assertEqual({one.way for row in (await self.view()).plans for one in row.ways}, {WAY_RENEW})

    async def test_a_right_that_is_missing_is_not_offered(self) -> None:
        with patch("app.services.staff_plan_change.may_charge_wallet", return_value=False):
            self.assertNotIn(PAY_WALLET, (await self.view()).plan(BIG).way(WAY_RENEW).payments)
        self.rights = {"update": False}
        with self.assertRaisesRegex(PermissionError, NO_RIGHT):
            await self.view()


class ChangeTests(StaffChangeCase):
    async def test_the_difference_is_taken_once_and_the_end_stays(self) -> None:
        ends, key = self.pg.info["expire"], secrets.token_hex(16)
        self.assertIn("پلن بزرگ", await self.change(key=key))
        self.assertEqual(await self.change(key=key), ALREADY_DONE)
        self.assertEqual((await self.wallet(), await self.plan_id(), self.pg.info["expire"]), (700, BIG, ends))
        self.assertEqual(self.pg.info["data_limit"], 50 * GB)
        self.assertEqual([one.status for one in await self.orders()], ["delivered"])
        log = await self.session.scalar(select(ShopStaffAction))
        self.assertEqual((log.action, log.target_id, log.amount, log.reason), ("service_plan_change", 1, 300, "درخواست مشتری"))
        notice = await self.session.scalar(select(CustomerNotice))
        self.assertEqual((notice.action, notice.bot_user_id), ("service_plan_change", 1))

    async def test_a_gift_takes_nothing_and_credits_nothing_later(self) -> None:
        await self.change(payment=PAY_FREE)
        self.assertEqual((await self.wallet(), await self.plan_id()), (1000, BIG))
        order = (await self.orders())[0]
        self.assertEqual((order.amount, order.status), (0, "delivered"))
        self.assertEqual(await self.session.scalar(select(Payment.amount).where(Payment.order_id == order.id)), 0)

    async def test_a_cheaper_plan_is_a_renewal_at_its_price(self) -> None:
        await self.change(CHEAP, WAY_RENEW, amount=150)
        self.assertEqual((await self.wallet(), await self.plan_id()), (850, CHEAP))
        await self.change(BIG, WAY_RENEW, PAY_FREE, 500)
        self.assertEqual((await self.wallet(), await self.plan_id()), (850, BIG))

    async def test_an_empty_wallet_leaves_nothing_behind(self) -> None:
        self.user.wallet_balance = 10
        await self.session.commit()
        key = secrets.token_hex(16)
        with self.assertRaises(ValueError):
            await self.change(key=key)
        self.assertEqual((await self.wallet(), await self.plan_id(), self.pg.writes), (10, 1, []))
        self.assertEqual([one.status for one in await self.orders()], ["cancelled"], "no open order to nag about")
        self.assertIsNone(await self.session.scalar(select(ShopStaffAction)))
        self.assertIsNone(await self.session.scalar(select(CustomerNotice)))

    async def test_a_panel_that_refuses_leaves_no_open_order(self) -> None:
        self.pg.reject = True
        for payment in (PAY_FREE, PAY_WALLET):
            with self.subTest(payment=payment):
                with self.assertRaisesRegex(ValueError, NOT_APPLIED[:15]):
                    await self.change(payment=payment)
                self.assertEqual((await self.wallet(), await self.plan_id()), (1000, 1))
                self.assertEqual({one.status for one in await self.orders()}, {"cancelled"}, "a free one could be taken later")
                self.assertIsNone(await self.session.scalar(select(ShopStaffAction)))
        self.pg.reject = False
        await self.change()
        self.assertEqual((await self.wallet(), await self.plan_id()), (700, BIG))

    async def test_a_lost_panel_answer_keeps_the_payment_and_is_not_repeated(self) -> None:
        self.pg.fail_after_write = True
        key = secrets.token_hex(16)
        with self.assertRaises(UnknownOutcome):
            await self.change(key=key)
        self.assertEqual(await self.wallet(), 700)
        self.assertEqual(await self.change(key=key), ALREADY_DONE)
        self.assertEqual((await self.wallet(), len(await self.orders())), (700, 1))

    async def test_an_old_price_an_unknown_plan_and_the_same_plan_are_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, PRICE_CHANGED[:15]):
            await self.change(amount=299)
        for plan_id in (999, 1):
            with self.subTest(plan_id=plan_id), self.assertRaisesRegex(ValueError, WAY_CLOSED[:15]):
                await self.change(plan_id, WAY_RENEW, amount=200)
        with self.assertRaisesRegex(ValueError, WAY_CLOSED[:15]):
            await self.change(payment="points")
        self.assertEqual((await self.wallet(), await self.orders()), (1000, []))


class InvoiceTests(StaffChangeCase):
    async def test_the_customer_pays_it_and_only_then_the_plan_changes(self) -> None:
        said = await self.change(payment=PAY_INVOICE)
        order = (await self.orders())[0]
        self.assertIn("فرستاده شد", said)
        self.assertEqual((order.status, order.amount, await self.wallet(), await self.plan_id()), ("pending", 300, 1000, 1))
        self.assertIn(f"pay:back:{order.id}", str(self.bot.mock_calls))
        self.assertIsNone(await self.session.scalar(select(CustomerNotice)))
        await pay_with_wallet(self.session, order, self.user)
        self.assertEqual((await self.wallet(), await self.plan_id()), (700, BIG))

    async def test_a_new_period_and_a_customer_without_telegram_get_none(self) -> None:
        with self.assertRaisesRegex(ValueError, NO_INVOICE[:15]):
            await self.change(way=WAY_FRESH, payment=PAY_INVOICE)
        self.user.telegram_id = -5
        await self.session.commit()
        with self.assertRaisesRegex(ValueError, NO_INVOICE[:15]):
            await self.change(payment=PAY_INVOICE)

    async def test_the_order_stays_when_the_message_does_not_arrive(self) -> None:
        self.bot.send_message.side_effect = self.bot.send_rich_message.side_effect = OSError("down")
        with patch("app.services.staff_plan_invoice.send_notice_card", AsyncMock(side_effect=OSError("down"))):
            self.assertIn("نرسید", await self.change(payment=PAY_INVOICE))
        self.assertEqual([one.status for one in await self.orders()], ["pending"])


class RightTests(StaffChangeCase):
    async def test_each_choice_needs_its_right(self) -> None:
        self.rights = {"update": False, "reset_usage": True}
        with self.assertRaisesRegex(PermissionError, NO_RIGHT):
            await self.change(payment=PAY_FREE)
        self.rights = {"update": True, "reset_usage": False}
        with self.assertRaises(PermissionError):
            await self.change(way=WAY_RENEW, amount=500)
        self.rights = dict(ALL)
        with self.assertRaisesRegex(PermissionError, NO_WALLET_RIGHT):
            await self.change(staff={"role": "reseller", "permissions": ["customer_services"], "bot_user_id": 2})
        self.assertEqual((await self.wallet(), await self.orders()), (1000, []))

    async def test_another_shop_or_another_customer_changes_nothing(self) -> None:
        with self.assertRaises(ValueError):
            await self.change(payment=PAY_FREE, shop_id=2)
        self.user = self.other
        with self.assertRaises(ValueError):
            await self.change(payment=PAY_FREE)
        self.assertEqual((await self.plan_id(), self.pg.writes, await self.orders()), (1, [], []))

    def test_the_wallet_right_belongs_to_the_shop(self) -> None:
        shop = {"role": "reseller", "permissions": ["wallet_adjust"], "bot_user_id": 2, "reseller_profile_id": 1}
        self.assertTrue(may_charge_wallet(shop, 2))
        self.assertFalse(may_charge_wallet(shop, 3))
        self.assertFalse(may_charge_wallet(shop, None))
        self.assertFalse(may_charge_wallet({**shop, "permissions": ["customer_services"]}, 2))
        self.assertTrue(may_charge_wallet(OWNER, None))
