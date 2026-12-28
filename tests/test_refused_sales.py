"""A sale the shop's panel account refuses is told to the shop's staff, once a day per reason."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError

from app.db.models import Order, PanelAlertState
from app.jobs import panel_alert_notifications as job
from app.services import provision_gate
from app.services.billing import BillingError
from app.services.delivery_recovery_policy import pending_buyer_note
from app.services.orders import create_custom_order, create_order
from app.services.panel_alert_notifications import KEY_CAPACITY
from app.services.pg_quota import PgQuotaError, PgUserBoundError, QuotaRefusal, assert_admin_can_write
from app.services.provision_gate import ProvisionBoundError, ProvisionError, ProvisionUnreadable
from app.services.refused_sales import ANNOUNCE_EVERY, NOTE_EVERY, note_refused_sale, refused_sale_signals
from app.services.volume_allocation import CUSTOMER_UNAVAILABLE_MSG, VolumeAllocationError
from tests.test_paid_order_undelivered import SHOP
from tests.test_sale_readiness import SaleTestCase

SECRET = "ادمین «shopadmin» محدود است"


class RefusedSaleTests(SaleTestCase):
    async def refuse(self, error: ProvisionError) -> None:
        self.create_gate.side_effect = error
        with self.assertRaisesRegex(ValueError, CUSTOMER_UNAVAILABLE_MSG):
            await create_order(self.session, user_id=1, plan_id=1)
        await self.session.rollback()

    async def tick(self) -> list[object]:
        """One run of the alert job's part; returns the signals it sent."""
        with patch.object(job, "_dispatch_dual_notify", AsyncMock(return_value=self.receivers)) as sent, patch.object(
            job, "_markup", AsyncMock(return_value=None)
        ), patch.object(job, "SEND_PAUSE_SECONDS", 0):
            for signal in await refused_sale_signals(self.session):
                await job.announce(SimpleNamespace(), self.session, signal)
        return sent.await_args_list

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.receivers = 1

    async def age(self, by: timedelta) -> None:
        await self.session.execute(update(PanelAlertState).values(
            notified_at=PanelAlertState.notified_at - by, checked_at=PanelAlertState.checked_at - by,
        ))
        await self.session.commit()

    async def states(self) -> list[PanelAlertState]:
        return list(await self.session.scalars(select(PanelAlertState).execution_options(populate_existing=True)))

    async def test_the_shop_is_told_once_however_many_buyers_were_refused(self) -> None:
        for _ in range(3):
            await self.refuse(ProvisionError(SECRET, refusal=QuotaRefusal.LIMITED))
        sent = await self.tick()
        self.assertEqual(len(sent), 1)
        self.assertEqual((sent[0].args[2], sent[0].kwargs["ticket_reseller_id"]), (KEY_CAPACITY, SHOP))
        self.assertNotIn("shopadmin", sent[0].args[3])
        await self.refuse(ProvisionError(SECRET, refusal=QuotaRefusal.LIMITED))
        self.assertEqual(await self.tick(), [])

    async def test_a_new_refusal_a_day_later_is_told_again_and_an_old_one_is_not(self) -> None:
        await self.refuse(ProvisionError(SECRET, refusal=QuotaRefusal.LIMITED))
        await self.tick()
        await self.age(ANNOUNCE_EVERY + timedelta(minutes=1))
        self.assertEqual(await self.tick(), [])
        await self.refuse(ProvisionError(SECRET, refusal=QuotaRefusal.LIMITED))
        self.assertEqual(len(await self.tick()), 1)

    async def test_another_reason_is_told_at_once(self) -> None:
        await self.refuse(ProvisionError(SECRET, refusal=QuotaRefusal.LIMITED))
        await self.tick()
        await self.refuse(ProvisionError(SECRET, refusal=QuotaRefusal.USERS_FULL))
        self.assertEqual(len(await self.tick()), 1)

    async def test_a_message_nobody_received_is_sent_on_the_next_run(self) -> None:
        await self.refuse(ProvisionError(SECRET, refusal=QuotaRefusal.DISABLED))
        self.receivers = 0
        await self.tick()
        self.receivers = 1
        self.assertEqual(len(await self.tick()), 1)

    async def test_limits_with_their_own_alert_and_a_silent_panel_are_not_noted(self) -> None:
        await self.refuse(ProvisionError(SECRET))
        self.create_gate.side_effect = ProvisionUnreadable("پاسخ نداد")
        await create_order(self.session, user_id=1, plan_id=1)
        self.assertEqual(await self.states(), [])

    async def test_a_size_the_buyer_chose_is_the_buyers_to_change(self) -> None:
        bound = ProvisionBoundError("حداکثر 5 گیگابایت", refusal=QuotaRefusal.USER_BOUNDS)
        self.create_gate.side_effect = bound
        with self.assertRaisesRegex(ValueError, "حداکثر 5"):
            await create_custom_order(self.session, user_id=1, data_limit_gb=10, duration_days=30)
        self.assertEqual(await self.states(), [])
        await self.refuse(bound)
        self.assertEqual([one.alert for one in await self.states()], ["sale_refused:user_bounds"])

    async def test_many_taps_write_once_in_a_while(self) -> None:
        await note_refused_sale(self.session, SHOP, QuotaRefusal.LIMITED)
        first = (await self.states())[0].checked_at
        await note_refused_sale(self.session, SHOP, QuotaRefusal.LIMITED)
        self.assertEqual((await self.states())[0].checked_at, first)
        await self.age(NOTE_EVERY + timedelta(seconds=1))
        await note_refused_sale(self.session, SHOP, QuotaRefusal.LIMITED)
        self.assertGreaterEqual((await self.states())[0].checked_at, first)

    async def test_the_buyer_is_answered_when_the_refusal_cannot_be_noted(self) -> None:
        broken = AsyncMock(side_effect=OperationalError("x", {}, Exception("down")))
        with patch("app.services.refused_sales.async_sessionmaker") as sessions:
            sessions.return_value.return_value.__aenter__ = AsyncMock(return_value=SimpleNamespace(execute=broken))
            sessions.return_value.return_value.__aexit__ = AsyncMock(return_value=False)
            await self.refuse(ProvisionError(SECRET, refusal=QuotaRefusal.LIMITED))

    async def test_every_reason_has_its_own_words(self) -> None:
        for refusal in QuotaRefusal:
            await note_refused_sale(self.session, SHOP, refusal)
        signals = await refused_sale_signals(self.session, now=datetime.now(timezone.utc))
        self.assertEqual(len({one.text for one in signals}), len(QuotaRefusal))

    async def test_the_reason_survives_the_gate_and_other_limits_have_none(self) -> None:
        for admin, refusal in (({"username": "a", "status": "disabled"}, QuotaRefusal.DISABLED),
                               ({"username": "a", "status": "limited"}, QuotaRefusal.LIMITED)):
            with self.subTest(refusal=refusal), self.assertRaises(PgQuotaError) as refused:
                assert_admin_can_write(admin)
            self.assertEqual(provision_gate._wrap(refused.exception).refusal, refusal)
        self.assertEqual(provision_gate._wrap(PgUserBoundError("x")).refusal, QuotaRefusal.USER_BOUNDS)
        for error in (BillingError("x"), VolumeAllocationError("x")):
            self.assertIsNone(provision_gate._wrap(error).refusal)

    async def test_a_waiting_buyer_is_not_told_a_cause_nobody_checked(self) -> None:
        for note in (None, "renew:5"):
            text = pending_buyer_note(Order(note=note, status="paid"), None)
            self.assertNotIn("موقت", text)
            self.assertIn("نیازی به پرداخت دوباره نیست", text)
